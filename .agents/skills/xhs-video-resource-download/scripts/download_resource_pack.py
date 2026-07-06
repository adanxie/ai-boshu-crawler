#!/usr/bin/env python3
"""Download a Xiaohongshu note with XHS-Downloader and build a media pack."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
DEFAULT_DOWNLOADER_DIR = Path(r"E:\projects\codexProjects\test\XHS-Downloader")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download a Xiaohongshu note and emit video, audio, metadata, hashes, and manifest.",
    )
    parser.add_argument("url", help="Direct Xiaohongshu/RedNote note URL")
    parser.add_argument(
        "--downloader-dir",
        type=Path,
        help=f"Path to JoeanAmier/XHS-Downloader. Defaults to {DEFAULT_DOWNLOADER_DIR}.",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("xhs-video-resource-packs"),
        help="Root folder for generated resource packs.",
    )
    parser.add_argument(
        "--run-dir",
        type=Path,
        help="Exact output folder for this note. Overrides the timestamped folder under --output-root.",
    )
    parser.add_argument(
        "--audio-format",
        choices=("m4a", "mp3", "wav"),
        default="m4a",
        help="Audio output format.",
    )
    parser.add_argument(
        "--language",
        choices=("zh_CN", "en_US"),
        default="zh_CN",
        help="XHS-Downloader language.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180,
        help="Command timeout in seconds for downloader and media tools.",
    )
    parser.add_argument(
        "--xhs-timeout",
        type=int,
        default=10,
        help="Network timeout passed to XHS-Downloader.",
    )
    parser.add_argument(
        "--proxy",
        help="Optional proxy passed to XHS-Downloader. Do not use this for cookies.",
    )
    return parser.parse_args()


def resolve_existing_dir(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {resolved}")
    return resolved


def find_downloader_dir(explicit: Path | None) -> Path:
    if explicit:
        downloader = resolve_existing_dir(explicit)
        if not downloader.joinpath("main.py").is_file():
            raise FileNotFoundError(f"main.py not found under downloader dir: {downloader}")
        return downloader

    if DEFAULT_DOWNLOADER_DIR.joinpath("main.py").is_file():
        return DEFAULT_DOWNLOADER_DIR

    roots = [Path.cwd().resolve(), SKILL_DIR]
    roots.extend(SKILL_DIR.parents)
    seen: set[Path] = set()
    for root in roots:
        root = root.resolve()
        if root in seen:
            continue
        seen.add(root)
        candidate = root / "XHS-Downloader"
        if candidate.joinpath("main.py").is_file():
            return candidate

    raise FileNotFoundError(
        f"Could not find XHS-Downloader at {DEFAULT_DOWNLOADER_DIR}. "
        "Pass --downloader-dir or place it in the workspace.",
    )


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise FileNotFoundError(f"Required command not found in PATH: {name}")
    return path


def note_id_from_url(url: str) -> str | None:
    patterns = (
        r"/(?:explore|discovery/item)/([^/?#]+)",
        r"/user/profile/[^/?#]+/([^/?#]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return sanitize_name(match.group(1))[:64]
    return None


def sanitize_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-._")
    return cleaned or "note"


def redact_text(value: Any) -> str:
    return re.sub(r"(xsec_token=)[^&\s]+", r"\1<redacted>", str(value or ""))


def sanitize_url_for_manifest(value: str) -> str:
    text = str(value or "").replace("&amp;", "&")
    try:
        parsed = urlsplit(text)
    except ValueError:
        return redact_text(text)
    query = [
        (key, item)
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() != "xsec_token"
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


def sanitize_command(command: list[str]) -> list[str]:
    return [redact_text(part) for part in command]


def sanitize_json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: sanitize_json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_json_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def make_run_dir(output_root: Path, url: str, run_dir: Path | None = None) -> Path:
    if run_dir:
        resolved = run_dir.expanduser().resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved

    output_root = output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    note_id = note_id_from_url(url) or "note"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = output_root / f"{stamp}-{note_id}"
    if not base.exists():
        base.mkdir(parents=True)
        return base
    for index in range(2, 1000):
        candidate = output_root / f"{stamp}-{note_id}-{index}"
        if not candidate.exists():
            candidate.mkdir(parents=True)
            return candidate
    raise FileExistsError(f"Could not create unique run directory under {output_root}")


def run_command(
    command: list[str],
    cwd: Path | None,
    timeout: int,
) -> dict[str, Any]:
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            env=env,
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
        return {
            "command": sanitize_command(command),
            "cwd": str(cwd) if cwd else None,
            "returncode": completed.returncode,
            "stdout": redact_text(completed.stdout),
            "stderr": redact_text(completed.stderr),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "command": sanitize_command(command),
            "cwd": str(cwd) if cwd else None,
            "returncode": None,
            "timeout": timeout,
            "stdout": redact_text(exc.stdout or ""),
            "stderr": redact_text(exc.stderr or ""),
            "error": "timeout",
        }


def list_mp4_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(
        [path for path in root.rglob("*.mp4") if path.is_file()],
        key=lambda path: (path.stat().st_size, path.stat().st_mtime),
        reverse=True,
    )


def looks_like_mp4(path: Path) -> bool:
    try:
        head = path.read_bytes()[:128]
    except OSError:
        return False
    return b"ftyp" in head[:64] or b"ftyp" in head


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def probe_media(path: Path, timeout: int) -> tuple[dict[str, Any], dict[str, Any]]:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration,size,format_name,bit_rate:stream=index,codec_type,codec_name,width,height,duration,bit_rate,sample_rate,channels",
        "-of",
        "json",
        str(path),
    ]
    result = run_command(command, cwd=None, timeout=timeout)
    if result["returncode"] != 0:
        raise RuntimeError(f"ffprobe failed: {result.get('stderr') or result.get('stdout')}")
    return json.loads(result["stdout"] or "{}"), result


def has_audio_stream(ffprobe_data: dict[str, Any]) -> bool:
    return any(stream.get("codec_type") == "audio" for stream in ffprobe_data.get("streams", []))


def extract_audio(
    video_path: Path,
    audio_path: Path,
    audio_format: str,
    timeout: int,
) -> dict[str, Any]:
    if audio_format == "m4a":
        copy_command = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-c:a",
            "copy",
            str(audio_path),
        ]
        result = run_command(copy_command, cwd=None, timeout=timeout)
        if result["returncode"] == 0 and audio_path.exists() and audio_path.stat().st_size > 0:
            result["mode"] = "stream_copy"
            return result
        transcode_command = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(audio_path),
        ]
        fallback = run_command(transcode_command, cwd=None, timeout=timeout)
        fallback["mode"] = "aac_fallback"
        fallback["previous_attempt"] = result
        return fallback

    if audio_format == "mp3":
        command = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            str(audio_path),
        ]
    else:
        command = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            str(audio_path),
        ]
    return run_command(command, cwd=None, timeout=timeout)


def write_hashes(path: Path, hashes: dict[str, str]) -> None:
    lines = [f"{value}  {name}" for name, value in sorted(hashes.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_xhs_detail_records(source_dir: Path) -> tuple[Path | None, list[dict[str, Any]]]:
    database = source_dir / "ExploreData.db"
    if not database.exists():
        matches = sorted(source_dir.rglob("ExploreData.db")) if source_dir.exists() else []
        database = matches[0] if matches else database
    if not database.exists():
        return None, []

    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("select * from explore_data").fetchall()
        return database, [dict(row) for row in rows]
    finally:
        connection.close()


def first_non_empty_record(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    for record in records:
        if record:
            return record
    return None


def build_video_copy(record: dict[str, Any] | None) -> dict[str, Any]:
    if not record:
        return {
            "available": False,
            "title": None,
            "description": None,
            "tags": None,
            "source_fields": ["作品标题", "作品描述", "作品标签"],
        }
    description = record.get("作品描述") or ""
    title = record.get("作品标题") or ""
    tags = record.get("作品标签") or ""
    return {
        "available": bool(title or description or tags),
        "title": title,
        "description": description,
        "tags": tags,
        "source_fields": ["作品标题", "作品描述", "作品标签"],
    }


def build_metadata(
    url: str,
    run_dir: Path,
    video_path: Path,
    audio_path: Path | None,
    ffprobe_data: dict[str, Any],
    hashes: dict[str, str],
) -> dict[str, Any]:
    streams = ffprobe_data.get("streams", [])
    format_data = ffprobe_data.get("format", {})
    return {
        "source_url": sanitize_url_for_manifest(url),
        "note_id": note_id_from_url(url),
        "run_dir": str(run_dir),
        "video_path": str(video_path),
        "audio_path": str(audio_path) if audio_path else None,
        "format": format_data,
        "streams": streams,
        "video_streams": [stream for stream in streams if stream.get("codec_type") == "video"],
        "audio_streams": [stream for stream in streams if stream.get("codec_type") == "audio"],
        "sha256": hashes,
    }


def main() -> int:
    args = parse_args()
    safe_source_url = sanitize_url_for_manifest(args.url)
    manifest: dict[str, Any] = {
        "status": "started",
        "source_url": safe_source_url,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }

    try:
        require_tool("uv")
        require_tool("ffmpeg")
        require_tool("ffprobe")
        downloader_dir = find_downloader_dir(args.downloader_dir)
        run_dir = make_run_dir(args.output_root, args.url, args.run_dir)
        source_dir_name = "source_download"
        source_dir = run_dir / source_dir_name
        manifest.update(
            {
                "run_dir": str(run_dir),
                "downloader_dir": str(downloader_dir),
                "source_download_dir": str(source_dir),
            }
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    manifest_path = run_dir / "manifest.json"

    downloader_command = [
        "uv",
        "run",
        "main.py",
        "-u",
        args.url,
        "-wp",
        str(run_dir),
        "-fn",
        source_dir_name,
        "-dr",
        "false",
        "-rd",
        "true",
        "-fm",
        "true",
        "-l",
        args.language,
        "-t",
        str(args.xhs_timeout),
    ]
    if args.proxy:
        downloader_command.extend(["-p", args.proxy])

    print(f"[INFO] Resource pack: {run_dir}")
    print(f"[INFO] Downloader: {downloader_dir}")
    downloader_result = run_command(downloader_command, cwd=downloader_dir, timeout=args.timeout)
    manifest["downloader"] = downloader_result

    if downloader_result["returncode"] != 0:
        manifest["status"] = "download_failed"
        write_json(manifest_path, manifest)
        print(f"[ERROR] XHS-Downloader failed. Manifest: {manifest_path}", file=sys.stderr)
        return 3

    xhs_detail_db_path, xhs_detail_records = read_xhs_detail_records(source_dir)
    xhs_detail_records = sanitize_json_value(xhs_detail_records)
    xhs_detail_path = run_dir / "xhs_detail.json"
    xhs_detail_payload = {
        "source_url": safe_source_url,
        "database_path": str(xhs_detail_db_path) if xhs_detail_db_path else None,
        "record_count": len(xhs_detail_records),
        "records": xhs_detail_records,
    }
    write_json(xhs_detail_path, xhs_detail_payload)
    primary_detail = first_non_empty_record(xhs_detail_records)
    manifest["xhs_detail"] = {
        "path": str(xhs_detail_path),
        "database_path": str(xhs_detail_db_path) if xhs_detail_db_path else None,
        "record_count": len(xhs_detail_records),
        "video_copy": build_video_copy(primary_detail),
        "stats": {
            "liked_count": primary_detail.get("点赞数量") if primary_detail else None,
            "comment_count": primary_detail.get("评论数量") if primary_detail else None,
            "collected_count": primary_detail.get("收藏数量") if primary_detail else None,
            "share_count": primary_detail.get("分享数量") if primary_detail else None,
        },
    }

    candidates = list_mp4_files(source_dir)
    if not candidates:
        candidates = list_mp4_files(run_dir)
    manifest["downloaded_mp4_candidates"] = [str(path) for path in candidates]

    if not candidates:
        manifest["status"] = "no_video_file"
        write_json(manifest_path, manifest)
        print(f"[ERROR] No MP4 file found. Manifest: {manifest_path}", file=sys.stderr)
        return 4

    downloaded_video = candidates[0]
    video_path = run_dir / "video.mp4"
    if downloaded_video.resolve() != video_path.resolve():
        shutil.copy2(downloaded_video, video_path)

    video_info = {
        "path": str(video_path),
        "source_path": str(downloaded_video),
        "bytes": video_path.stat().st_size,
        "looks_like_mp4": looks_like_mp4(video_path),
        "sha256": sha256_file(video_path),
    }
    manifest["video"] = video_info
    if not video_info["looks_like_mp4"]:
        manifest["status"] = "invalid_video_file"
        write_json(manifest_path, manifest)
        print(f"[ERROR] Downloaded file does not look like MP4. Manifest: {manifest_path}", file=sys.stderr)
        return 5

    try:
        ffprobe_data, ffprobe_result = probe_media(video_path, args.timeout)
    except Exception as exc:
        manifest["status"] = "ffprobe_failed"
        manifest["ffprobe_error"] = str(exc)
        write_json(manifest_path, manifest)
        print(f"[ERROR] ffprobe failed. Manifest: {manifest_path}", file=sys.stderr)
        return 6

    manifest["ffprobe"] = ffprobe_result
    ffprobe_path = run_dir / "ffprobe.json"
    write_json(ffprobe_path, ffprobe_data)

    if not any(stream.get("codec_type") == "video" for stream in ffprobe_data.get("streams", [])):
        manifest["status"] = "no_video_stream"
        write_json(manifest_path, manifest)
        print(f"[ERROR] No video stream found. Manifest: {manifest_path}", file=sys.stderr)
        return 7

    audio_path: Path | None = None
    audio_info: dict[str, Any] = {"status": "no_audio_stream", "path": None}
    if has_audio_stream(ffprobe_data):
        audio_path = run_dir / f"audio.{args.audio_format}"
        audio_result = extract_audio(video_path, audio_path, args.audio_format, args.timeout)
        audio_info = {
            "status": "success" if audio_result["returncode"] == 0 and audio_path.exists() else "failed",
            "path": str(audio_path),
            "bytes": audio_path.stat().st_size if audio_path.exists() else 0,
            "command_result": audio_result,
        }
        if audio_info["status"] != "success":
            manifest["status"] = "audio_failed"
            manifest["audio"] = audio_info
            write_json(manifest_path, manifest)
            print(f"[ERROR] Audio extraction failed. Manifest: {manifest_path}", file=sys.stderr)
            return 8
        audio_info["sha256"] = sha256_file(audio_path)

    hashes = {"video.mp4": video_info["sha256"]}
    if audio_path and audio_path.exists():
        hashes[audio_path.name] = sha256_file(audio_path)

    metadata = build_metadata(safe_source_url, run_dir, video_path, audio_path, ffprobe_data, hashes)
    metadata_path = run_dir / "metadata.json"
    hashes_path = run_dir / "hashes.sha256"
    write_json(metadata_path, metadata)
    write_hashes(hashes_path, hashes)

    manifest.update(
        {
            "status": "success",
            "metadata_path": str(metadata_path),
            "xhs_detail_path": str(xhs_detail_path),
            "ffprobe_path": str(ffprobe_path),
            "hashes_path": str(hashes_path),
            "audio": audio_info,
            "sha256": hashes,
        }
    )
    write_json(manifest_path, manifest)
    print(f"[OK] Video: {video_path}")
    if audio_path:
        print(f"[OK] Audio: {audio_path}")
    print(f"[OK] Metadata: {metadata_path}")
    print(f"[OK] XHS detail: {xhs_detail_path}")
    print(f"[OK] Manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
