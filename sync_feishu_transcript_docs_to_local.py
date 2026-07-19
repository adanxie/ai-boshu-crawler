from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from sync_feishu_base_to_local import (
    CONFIG_PATH,
    DEFAULT_DB_PATH,
    MANIFEST_ROOT,
    ROOT,
    TIME_FORMAT,
    command_env,
    connect_db,
    ensure_schema,
    resolve_lark_cli_binary,
    ts_slug,
    write_json_atomic,
)

DEFAULT_OUTPUT_ROOT = ROOT / "downloads" / "feishu-docs"
MARKDOWN_TARGET_PATTERN = re.compile(r"\[[^]]*\]\((https?://[^\s)>]+)\)")
URL_PATTERN = re.compile(r"https?://[^\s\])>]+")
DOCUMENT_PATH_PATTERN = re.compile(r"^/(?:docx|wiki)/[^/]+/?$")


@dataclass(frozen=True)
class MirrorCandidate:
    video_record_id: str
    video_title: str
    platform: str
    document_url: str
    raw_document_value: str
    source_video_modified_at: str


@dataclass(frozen=True)
class FetchedDocument:
    document_id: str
    revision_id: int
    content: str


@dataclass(frozen=True)
class MirrorResult:
    video_record_id: str
    status: str
    revision_id: int | None = None
    local_markdown_path: str = ""
    error: str = ""


DocumentFetcher = Callable[..., FetchedDocument]


def now_str() -> str:
    return datetime.now().strftime(TIME_FORMAT)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mirror Feishu 视频口播稿 documents to local Markdown files."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--record-id", action="append", default=[])
    parser.add_argument("--max-records", type=int)
    parser.add_argument(
        "--force",
        action="store_true",
        help="Fetch full document bodies even when the stored revision is current.",
    )
    return parser.parse_args()


def extract_document_url(value: Any) -> str:
    text = str(value or "").strip()
    markdown_match = MARKDOWN_TARGET_PATTERN.search(text)
    match = markdown_match or URL_PATTERN.search(text)
    url = match.group(1) if markdown_match else (match.group(0) if match else "")
    if not url:
        return ""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    allowed_host = any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in ("feishu.cn", "larksuite.com", "doubao.com")
    )
    if parsed.scheme not in ("http", "https") or not allowed_host:
        return ""
    return url if DOCUMENT_PATH_PATTERN.match(parsed.path) else ""


def load_profile(config_path: Path) -> str:
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    profile = str(payload.get("profile") or "").strip()
    if not profile:
        raise RuntimeError(f"Missing profile in {config_path}")
    return profile


def run_docs_fetch(
    profile: str,
    document_url: str,
    *,
    scope: str,
    revision_id: int | None = None,
    timeout: int = 120,
) -> FetchedDocument:
    args = [
        str(resolve_lark_cli_binary()),
        "--profile",
        profile,
        "docs",
        "+fetch",
        "--as",
        "user",
        "--doc",
        document_url,
        "--doc-format",
        "markdown",
        "--detail",
        "simple",
        "--scope",
        scope,
    ]
    if scope == "outline":
        args.extend(["--max-depth", "1"])
    if revision_id is not None:
        args.extend(["--revision-id", str(revision_id)])
    args.extend(["--format", "json"])
    result = subprocess.run(
        args,
        cwd=ROOT,
        env=command_env(),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if result.returncode != 0:
        error_message = result.stderr.strip()[-1200:] or "no error details"
        raise RuntimeError(
            f"lark-cli docs +fetch failed with exit {result.returncode}; "
            f"stderr={error_message!r}"
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("lark-cli docs +fetch returned malformed JSON") from exc
    if payload.get("ok") is not True:
        error = payload.get("error") or {}
        raise RuntimeError(
            f"lark-cli docs +fetch returned not ok: "
            f"{error.get('code') or error.get('type')}: {error.get('message') or 'unknown error'}"
        )
    document = ((payload.get("data") or {}).get("document") or {})
    document_id = str(document.get("document_id") or "").strip()
    revision = document.get("revision_id")
    if not document_id or revision is None:
        raise RuntimeError("Feishu document response is missing document_id or revision_id")
    return FetchedDocument(
        document_id=document_id,
        revision_id=int(revision),
        content=str(document.get("content") or ""),
    )


def load_candidates(
    connection: sqlite3.Connection,
    *,
    record_ids: list[str] | None = None,
    max_records: int | None = None,
) -> list[MirrorCandidate]:
    params: list[Any] = []
    where = ["transcript_document_url IS NOT NULL", "trim(transcript_document_url) <> ''"]
    if record_ids:
        placeholders = ",".join("?" for _ in record_ids)
        where.append(f"record_id IN ({placeholders})")
        params.extend(record_ids)
    query = f"""
        SELECT record_id, video_title, platform, transcript_document_url, feishu_modified_at
        FROM videos_readable
        WHERE {' AND '.join(where)}
        ORDER BY published_at DESC, record_id DESC
    """
    if max_records is not None:
        if max_records < 1:
            raise ValueError("max_records must be >= 1")
        query += " LIMIT ?"
        params.append(max_records)
    candidates: list[MirrorCandidate] = []
    for row in connection.execute(query, params):
        raw_document_value = str(row["transcript_document_url"] or "").strip()
        document_url = extract_document_url(raw_document_value)
        candidates.append(
            MirrorCandidate(
                video_record_id=row["record_id"],
                video_title=row["video_title"] or "",
                platform=row["platform"] or "",
                document_url=document_url,
                raw_document_value=raw_document_value,
                source_video_modified_at=row["feishu_modified_at"] or "",
            )
        )
    return candidates


def stored_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def resolve_stored_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(content, encoding="utf-8", newline="\n")
    temp.replace(path)


def normalized_markdown(content: str) -> str:
    normalized = content.replace("\r\n", "\n").replace("\r", "\n").rstrip()
    return normalized + "\n" if normalized else ""


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def existing_mirror(
    connection: sqlite3.Connection, video_record_id: str
) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM video_transcript_mirrors WHERE video_record_id = ?",
        (video_record_id,),
    ).fetchone()


def current_video_document_url(
    connection: sqlite3.Connection, video_record_id: str
) -> str:
    row = connection.execute(
        "SELECT transcript_document_url FROM videos_readable WHERE record_id = ?",
        (video_record_id,),
    ).fetchone()
    return extract_document_url(row["transcript_document_url"]) if row else ""


def assert_candidate_is_current(
    connection: sqlite3.Connection, candidate: MirrorCandidate
) -> None:
    current_url = current_video_document_url(connection, candidate.video_record_id)
    if current_url != candidate.document_url:
        raise RuntimeError("Video transcript document link changed during mirror sync")


def mark_unchanged(
    connection: sqlite3.Connection,
    candidate: MirrorCandidate,
    probe: FetchedDocument,
    checked_at: str,
) -> MirrorResult:
    assert_candidate_is_current(connection, candidate)
    current = existing_mirror(connection, candidate.video_record_id)
    if not current or current["document_url"] != candidate.document_url:
        raise RuntimeError("Stored mirror source changed during revision check")
    if current["document_id"] != probe.document_id:
        raise RuntimeError("Feishu document identity changed without a URL change")
    if current["revision_id"] != probe.revision_id:
        raise RuntimeError("Stored mirror revision changed during revision check")
    connection.execute(
        """
        UPDATE video_transcript_mirrors
        SET document_url = ?, document_id = ?, revision_id = ?, sync_status = 'ok',
            error_message = NULL, checked_at = ?, source_video_modified_at = ?
        WHERE video_record_id = ?
        """,
        (
            candidate.document_url,
            probe.document_id,
            probe.revision_id,
            checked_at,
            candidate.source_video_modified_at,
            candidate.video_record_id,
        ),
    )
    connection.commit()
    row = existing_mirror(connection, candidate.video_record_id)
    return MirrorResult(
        video_record_id=candidate.video_record_id,
        status="unchanged",
        revision_id=probe.revision_id,
        local_markdown_path=(row["local_markdown_path"] if row else "") or "",
    )


def save_mirror(
    connection: sqlite3.Connection,
    candidate: MirrorCandidate,
    document: FetchedDocument,
    output_root: Path,
    checked_at: str,
) -> MirrorResult:
    content = normalized_markdown(document.content)
    if not content.strip():
        raise RuntimeError("Feishu transcript document is empty")
    digest = content_hash(content)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", candidate.video_record_id):
        raise RuntimeError("Invalid video record id for local mirror path")
    document_key = hashlib.sha256(document.document_id.encode("utf-8")).hexdigest()[:10]
    file_stem = f"rev-{document.revision_id}-{document_key}-{digest[:12]}"
    target_dir = output_root / candidate.video_record_id / "revisions"
    markdown_path = target_dir / f"{file_stem}.md"
    metadata_path = target_dir / f"{file_stem}.json"
    write_text_atomic(markdown_path, content)
    metadata = {
        "video_record_id": candidate.video_record_id,
        "video_title": candidate.video_title,
        "platform": candidate.platform,
        "document_url": candidate.document_url,
        "document_id": document.document_id,
        "revision_id": document.revision_id,
        "content_sha256": digest,
        "content_bytes": len(content.encode("utf-8")),
        "mirrored_at": checked_at,
    }
    write_json_atomic(metadata_path, metadata)
    local_path = stored_path(markdown_path)
    assert_candidate_is_current(connection, candidate)
    current = existing_mirror(connection, candidate.video_record_id)
    if (
        current
        and current["document_url"] == candidate.document_url
        and current["document_id"] == document.document_id
        and current["revision_id"] is not None
        and int(current["revision_id"]) > document.revision_id
    ):
        return MirrorResult(
            video_record_id=candidate.video_record_id,
            status="unchanged",
            revision_id=int(current["revision_id"]),
            local_markdown_path=current["local_markdown_path"] or "",
        )
    connection.execute(
        """
        INSERT INTO video_transcript_mirrors (
            video_record_id, document_url, document_id, revision_id,
            local_markdown_path, content_sha256, content_bytes, sync_status,
            error_message, checked_at, mirrored_at, source_video_modified_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ok', NULL, ?, ?, ?)
        ON CONFLICT(video_record_id) DO UPDATE SET
            document_url = excluded.document_url,
            document_id = excluded.document_id,
            revision_id = excluded.revision_id,
            local_markdown_path = excluded.local_markdown_path,
            content_sha256 = excluded.content_sha256,
            content_bytes = excluded.content_bytes,
            sync_status = 'ok',
            error_message = NULL,
            checked_at = excluded.checked_at,
            mirrored_at = excluded.mirrored_at,
            source_video_modified_at = excluded.source_video_modified_at
        """,
        (
            candidate.video_record_id,
            candidate.document_url,
            document.document_id,
            document.revision_id,
            local_path,
            digest,
            metadata["content_bytes"],
            checked_at,
            checked_at,
            candidate.source_video_modified_at,
        ),
    )
    connection.commit()
    return MirrorResult(
        video_record_id=candidate.video_record_id,
        status="mirrored",
        revision_id=document.revision_id,
        local_markdown_path=local_path,
    )


def mark_error(
    connection: sqlite3.Connection,
    candidate: MirrorCandidate,
    error: Exception,
    checked_at: str,
) -> MirrorResult:
    message = str(error)[:2000]
    source_value = candidate.document_url or candidate.raw_document_value
    connection.execute(
        """
        INSERT INTO video_transcript_mirrors (
            video_record_id, document_url, sync_status, error_message,
            checked_at, source_video_modified_at
        ) VALUES (?, ?, 'error', ?, ?, ?)
        ON CONFLICT(video_record_id) DO UPDATE SET
            sync_status = 'error',
            error_message = excluded.error_message,
            checked_at = excluded.checked_at,
            source_video_modified_at = excluded.source_video_modified_at
        """,
        (
            candidate.video_record_id,
            source_value,
            message,
            checked_at,
            candidate.source_video_modified_at,
        ),
    )
    connection.commit()
    return MirrorResult(
        video_record_id=candidate.video_record_id,
        status="error",
        error=message,
    )


def mirror_candidate(
    connection: sqlite3.Connection,
    candidate: MirrorCandidate,
    *,
    profile: str,
    output_root: Path,
    force: bool = False,
    fetcher: DocumentFetcher = run_docs_fetch,
) -> MirrorResult:
    checked_at = now_str()
    if not candidate.document_url:
        raise RuntimeError("视频口播稿字段不是有效的飞书 Docx/Wiki 链接")
    current = existing_mirror(connection, candidate.video_record_id)
    current_path = (
        resolve_stored_path(current["local_markdown_path"])
        if current and current["local_markdown_path"]
        else None
    )
    same_source = bool(current and current["document_url"] == candidate.document_url)
    if not force and same_source and current_path and current_path.is_file():
        probe = fetcher(profile, candidate.document_url, scope="outline", revision_id=None)
        if current["revision_id"] == probe.revision_id:
            return mark_unchanged(connection, candidate, probe, checked_at)
        document = fetcher(
            profile,
            candidate.document_url,
            scope="full",
            revision_id=probe.revision_id,
        )
    else:
        document = fetcher(
            profile,
            candidate.document_url,
            scope="full",
            revision_id=None,
        )
    return save_mirror(connection, candidate, document, output_root, checked_at)


def mark_orphaned(connection: sqlite3.Connection, checked_at: str) -> int:
    cursor = connection.execute(
        """
        UPDATE video_transcript_mirrors
        SET sync_status = 'orphaned', error_message = NULL, checked_at = ?
        WHERE video_record_id NOT IN (
            SELECT record_id
            FROM videos_readable
            WHERE transcript_document_url IS NOT NULL
              AND trim(transcript_document_url) <> ''
        )
        """,
        (checked_at,),
    )
    connection.commit()
    return cursor.rowcount


def sync_mirrors(
    connection: sqlite3.Connection,
    candidates: list[MirrorCandidate],
    *,
    profile: str,
    output_root: Path,
    force: bool = False,
    fetcher: DocumentFetcher = run_docs_fetch,
) -> list[MirrorResult]:
    results: list[MirrorResult] = []
    total = len(candidates)
    for index, candidate in enumerate(candidates, start=1):
        try:
            result = mirror_candidate(
                connection,
                candidate,
                profile=profile,
                output_root=output_root,
                force=force,
                fetcher=fetcher,
            )
        except Exception as exc:  # Keep previous good mirror and continue the batch.
            result = mark_error(connection, candidate, exc, now_str())
        results.append(result)
        print(
            f"[transcript-mirror] {index}/{total} "
            f"{candidate.video_record_id} {result.status}"
        )
    return results


@contextlib.contextmanager
def mirror_run_lock(output_root: Path):
    output_root.mkdir(parents=True, exist_ok=True)
    lock_path = output_root / ".sync.lock"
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
        raise RuntimeError("Another transcript mirror process is already running") from exc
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


def main() -> int:
    args = parse_args()
    started_at = now_str()
    connection: sqlite3.Connection | None = None
    candidates: list[MirrorCandidate] = []
    results: list[MirrorResult] = []
    orphaned = 0
    fatal_error = ""
    try:
        with mirror_run_lock(args.output_root):
            profile = load_profile(args.config)
            connection = connect_db(args.db)
            ensure_schema(connection)
            candidates = load_candidates(
                connection,
                record_ids=args.record_id,
                max_records=args.max_records,
            )
            results = sync_mirrors(
                connection,
                candidates,
                profile=profile,
                output_root=args.output_root,
                force=args.force,
            )
            if not args.record_id and args.max_records is None:
                orphaned = mark_orphaned(connection, now_str())
    except Exception as exc:
        fatal_error = str(exc)[:2000]
    finally:
        if connection is not None:
            connection.close()

    counts = {
        status: sum(result.status == status for result in results)
        for status in ("mirrored", "unchanged", "error")
    }
    manifest_path = MANIFEST_ROOT / f"{ts_slug()}-feishu-transcript-mirror.json"
    manifest = {
        "status": "failed" if fatal_error or counts["error"] else "success",
        "started_at": started_at,
        "ended_at": now_str(),
        "database": str(args.db.resolve()),
        "output_root": str(args.output_root.resolve()),
        "candidate_count": len(candidates),
        "counts": {**counts, "orphaned": orphaned},
        "fatal_error": fatal_error,
        "results": [asdict(result) for result in results],
    }
    try:
        write_json_atomic(manifest_path, manifest)
    except Exception as exc:
        print(
            json.dumps(
                {
                    "manifest": str(manifest_path),
                    "fatal_error": f"Failed to write manifest: {exc}",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    summary = {
        "manifest": str(manifest_path),
        "candidates": len(candidates),
        **counts,
        "orphaned": orphaned,
        "fatal_error": fatal_error,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if fatal_error or counts["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
