from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from durable_progress import emit_durable
from sync_feishu_base_to_local import (
    MANIFEST_ROOT,
    ROOT,
    TIME_FORMAT,
    write_json_atomic,
)


PIPELINE_LOCK_PATH = ROOT / "downloads" / "feishu-base" / ".local-sync-pipeline.lock"
PIPELINE_MANIFEST_SUFFIX = "-feishu-local-pipeline.json"
PIPELINE_LOG_PATH = ROOT / "downloads" / "logs" / "feishu-local-pipeline.log"


@dataclass(frozen=True)
class StageSpec:
    name: str
    script_path: Path
    manifest_pattern: str


@dataclass(frozen=True)
class StageResult:
    name: str
    status: str
    exit_code: int | None
    manifest_path: str = ""
    manifest_status: str = ""
    summary: dict[str, Any] | None = None
    error: str = ""


STAGES = (
    StageSpec(
        name="feishu_base_sync",
        script_path=ROOT / "sync_feishu_base_to_local.py",
        manifest_pattern="*-feishu-local-sync.json",
    ),
    StageSpec(
        name="readable_transcript_sync",
        script_path=ROOT / "sync_feishu_transcript_docs_to_local.py",
        manifest_pattern="*-feishu-transcript-mirror.json",
    ),
)


ProcessRunner = Callable[..., subprocess.CompletedProcess[Any]]


def now_str() -> str:
    return datetime.now().strftime(TIME_FORMAT)


def pipeline_slug() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def manifest_snapshot(root: Path, pattern: str) -> dict[Path, tuple[int, int]]:
    snapshot: dict[Path, tuple[int, int]] = {}
    if not root.exists():
        return snapshot
    for path in root.glob(pattern):
        if path.is_file():
            stat = path.stat()
            snapshot[path.resolve()] = (stat.st_mtime_ns, stat.st_size)
    return snapshot


def changed_manifest(
    before: dict[Path, tuple[int, int]], root: Path, pattern: str
) -> Path | None:
    after = manifest_snapshot(root, pattern)
    changed = [
        path for path, signature in after.items() if before.get(path) != signature
    ]
    if not changed:
        return None
    return max(changed, key=lambda path: (after[path][0], path.name))


def load_manifest(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read stage manifest {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Stage manifest is not a JSON object: {path}")
    return payload


def stage_summary(stage: StageSpec, payload: dict[str, Any]) -> dict[str, Any]:
    if stage.name == "feishu_base_sync":
        value = payload.get("summary")
    else:
        value = payload.get("counts")
    return value if isinstance(value, dict) else {}


def run_stage(
    stage: StageSpec,
    *,
    root: Path,
    manifest_root: Path,
    runner: ProcessRunner,
) -> StageResult:
    if not stage.script_path.is_file():
        return StageResult(
            name=stage.name,
            status="failed",
            exit_code=None,
            error=f"Stage script does not exist: {stage.script_path}",
        )
    before = manifest_snapshot(manifest_root, stage.manifest_pattern)
    command = [sys.executable, str(stage.script_path)]
    emit_durable(
        f"[feishu-local-pipeline] starting {stage.name}",
        log_path=PIPELINE_LOG_PATH,
    )
    try:
        completed = runner(command, cwd=root)
    except Exception as exc:
        return StageResult(
            name=stage.name,
            status="failed",
            exit_code=None,
            error=f"Failed to launch {stage.name}: {exc}",
        )
    manifest_path = changed_manifest(before, manifest_root, stage.manifest_pattern)
    payload: dict[str, Any] = {}
    manifest_error = ""
    if manifest_path is None:
        manifest_error = (
            f"{stage.name} did not create or update a {stage.manifest_pattern} manifest"
        )
    else:
        try:
            payload = load_manifest(manifest_path)
        except RuntimeError as exc:
            manifest_error = str(exc)
    manifest_status = str(payload.get("status") or "")
    error_parts: list[str] = []
    if completed.returncode != 0:
        error_parts.append(f"{stage.name} exited with code {completed.returncode}")
    if manifest_error:
        error_parts.append(manifest_error)
    elif manifest_status != "success":
        error_parts.append(
            f"{stage.name} manifest status is {manifest_status or 'missing'}"
        )
    status = "failed" if error_parts else "success"
    result = StageResult(
        name=stage.name,
        status=status,
        exit_code=completed.returncode,
        manifest_path=str(manifest_path) if manifest_path else "",
        manifest_status=manifest_status,
        summary=stage_summary(stage, payload),
        error="; ".join(error_parts),
    )
    emit_durable(
        f"[feishu-local-pipeline] finished {stage.name} status={result.status}",
        log_path=PIPELINE_LOG_PATH,
    )
    return result


@contextlib.contextmanager
def pipeline_run_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
    except OSError as exc:
        handle.close()
        raise RuntimeError("Another Feishu local sync pipeline is already running") from exc
    try:
        yield
    finally:
        if locked:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def run_pipeline(
    *,
    root: Path = ROOT,
    manifest_root: Path = MANIFEST_ROOT,
    lock_path: Path = PIPELINE_LOCK_PATH,
    stages: tuple[StageSpec, ...] = STAGES,
    runner: ProcessRunner = subprocess.run,
) -> int:
    started_at = now_str()
    results: list[StageResult] = []
    fatal_error = ""
    try:
        with pipeline_run_lock(lock_path):
            for stage in stages:
                result = run_stage(
                    stage,
                    root=root,
                    manifest_root=manifest_root,
                    runner=runner,
                )
                results.append(result)
                if result.status != "success":
                    fatal_error = result.error
                    break
    except Exception as exc:
        fatal_error = str(exc)[:2000]

    success = not fatal_error and len(results) == len(stages)
    manifest_root.mkdir(parents=True, exist_ok=True)
    manifest_path = manifest_root / f"{pipeline_slug()}{PIPELINE_MANIFEST_SUFFIX}"
    manifest = {
        "status": "success" if success else "failed",
        "started_at": started_at,
        "ended_at": now_str(),
        "root": str(root.resolve()),
        "stages": [asdict(result) for result in results],
        "fatal_error": fatal_error,
    }
    try:
        write_json_atomic(manifest_path, manifest)
    except Exception as exc:
        emit_durable(
            json.dumps(
                {
                    "status": "failed",
                    "fatal_error": f"Failed to write pipeline manifest: {exc}",
                },
                ensure_ascii=False,
                indent=2,
            ),
            log_path=PIPELINE_LOG_PATH,
        )
        return 1
    emit_durable(
        json.dumps(
            {
                "status": manifest["status"],
                "manifest": str(manifest_path),
                "stages": [
                    {
                        "name": result.name,
                        "status": result.status,
                        "manifest": result.manifest_path,
                        "summary": result.summary,
                    }
                    for result in results
                ],
                "fatal_error": fatal_error,
            },
            ensure_ascii=False,
            indent=2,
        ),
        log_path=PIPELINE_LOG_PATH,
    )
    return 0 if success else 1


def main() -> int:
    return run_pipeline()


if __name__ == "__main__":
    raise SystemExit(main())
