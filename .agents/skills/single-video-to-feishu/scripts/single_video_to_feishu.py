#!/usr/bin/env python3
"""Download one Bilibili/Douyin/Xiaohongshu URL and sync it into Feishu 视频."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit, urlunsplit


SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parents[3]
FAVORITES_ROOT = ROOT / "downloads" / "favorites"
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
XHS_RESOURCE_SCRIPT = ROOT / ".agents" / "skills" / "xhs-video-resource-download" / "scripts" / "download_resource_pack.py"
PLATFORM_LABELS = {"bilibili": "B站", "douyin": "抖音", "xiaohongshu": "小红书"}
VIDEO_RECORD_FIELDS = [
    "视频标题",
    "平台",
    "平台视频ID",
    "视频链接",
    "关联博主",
    "发布时间",
    "时长秒",
    "视频下载状态",
    "视频文件路径",
    "元数据文件路径",
    "视频文案路径",
    "封面文件路径",
    "音频文件路径",
    "音频状态",
    "转写状态",
    "原始文案路径",
    "清洗文案路径",
    "内容摘要",
    "关键要点",
    "视频口播稿",
    "评论抓取状态",
    "已抓评论数",
    "评论文件路径",
    "最近采集时间",
]

BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
AV_RE = re.compile(r"(?:^|[/_\-?&=])av?(\d{4,})(?:\D|$)", re.IGNORECASE)
DOUYIN_AWEME_RE = re.compile(r"/video/(\d+)")
XHS_NOTE_RE = re.compile(r"/(?:explore|discovery/item)/([0-9a-fA-F]{20,32})")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_json(path: Path | str | None) -> dict[str, Any]:
    if not path:
        return {}
    with Path(path).open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def read_text(path: Path | str | None) -> str:
    if not path:
        return ""
    return Path(path).read_text(encoding="utf-8", errors="replace")


def compact_text(value: str) -> str:
    return re.sub(r"\s+", "", value or "")


def ensure_root_on_path() -> None:
    root_text = str(ROOT)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)


def resolve_repo_path(path: Path | str | None) -> Path | None:
    if not path:
        return None
    result = Path(path)
    if not result.is_absolute():
        result = ROOT / result
    return result


def json_from_stdout(stdout: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    found: dict[str, Any] = {}
    for index, char in enumerate(stdout or ""):
        if char != "{":
            continue
        tail = stdout[index:]
        try:
            value, end = decoder.raw_decode(tail)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and not tail[end:].strip():
            found = value
    return found


def command_tail(value: str, limit: int = 3000) -> str:
    return (value or "")[-limit:]


def run_python_step(name: str, script: Path, args: list[str], *, timeout: int | None = None) -> dict[str, Any]:
    command = [sys.executable, str(script), *args]
    proc = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    payload = json_from_stdout(proc.stdout)
    result = {
        "name": name,
        "command": command,
        "returncode": proc.returncode,
        "stdout_tail": command_tail(proc.stdout),
        "stderr_tail": command_tail(proc.stderr),
        "payload": payload,
    }
    if payload.get("manifest"):
        result["manifest_path"] = payload.get("manifest")
    if payload.get("summary"):
        result["summary"] = payload.get("summary")
    if proc.returncode != 0:
        raise RuntimeError(
            f"{name} failed with code {proc.returncode}\n"
            f"stdout:\n{command_tail(proc.stdout)}\n"
            f"stderr:\n{command_tail(proc.stderr)}"
        )
    return result


def detect_platform(url: str, explicit: str) -> str:
    if explicit != "auto":
        return explicit
    text = url.lower()
    if "bilibili.com" in text or "b23.tv" in text or BVID_RE.search(url):
        return "bilibili"
    if "douyin.com" in text or "iesdouyin.com" in text:
        return "douyin"
    if "xiaohongshu.com" in text or "xhslink.com" in text or "xhs.cn" in text:
        return "xiaohongshu"
    raise RuntimeError("Could not detect platform from URL. Pass --platform bilibili|douyin|xiaohongshu.")


def http_resolve_url(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(urllib.request.getproxies()))
    with opener.open(request, timeout=20) as response:
        return response.geturl()


def canonical_bili_url(bvid: str) -> str:
    return f"https://www.bilibili.com/video/{bvid}/"


def resolve_bili_target(url: str) -> tuple[str, str]:
    ensure_root_on_path()
    import download_bili_following_latest as bili

    resolved_url = url
    match = BVID_RE.search(resolved_url)
    if not match and "b23.tv" in resolved_url.lower():
        try:
            resolved_url = http_resolve_url(resolved_url)
            match = BVID_RE.search(resolved_url)
        except Exception:
            match = None
    if match:
        bvid = match.group(1)
        return bvid, canonical_bili_url(bvid)

    av_match = AV_RE.search(resolved_url)
    if av_match:
        aid = av_match.group(1)
        payload = bili.api_get_json(
            f"https://api.bilibili.com/x/web-interface/view?aid={aid}",
            referer=resolved_url,
        )
        data = payload.get("data") or {}
        bvid = str(data.get("bvid") or "").strip()
        if bvid:
            return bvid, canonical_bili_url(bvid)

    raise RuntimeError("Could not resolve a Bilibili BVID. Use a final BV video URL if this was a short link.")


def note_id_from_xhs_url(url: str) -> str:
    match = XHS_NOTE_RE.search(url or "")
    return match.group(1) if match else ""


def sanitize_xhs_url(url: str, note_id: str) -> str:
    if note_id:
        return f"https://www.xiaohongshu.com/explore/{note_id}"
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def first_xhs_detail(manifest: dict[str, Any]) -> tuple[str, str]:
    video_copy = ((manifest.get("xhs_detail") or {}).get("video_copy") or {})
    title = str(video_copy.get("title") or "").strip()
    description = str(video_copy.get("description") or "").strip()
    tags = str(video_copy.get("tags") or "").strip()
    raw_text = "\n".join(part for part in [description, tags] if part).strip()
    return title, raw_text


def download_bilibili(url: str, args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    ensure_root_on_path()
    import download_bili_following_latest as bili

    bvid, video_url = resolve_bili_target(url)
    started = time.perf_counter()
    creator = {"mid": "single-video", "name": "B站单条视频", "record_id": ""}
    video = {"bvid": bvid, "url": video_url, "title": bvid}
    media_path, info_path, stderr_tail, note = bili.download_video(
        video,
        creator,
        retries=args.bili_retries,
        use_cookies=not args.bili_no_cookies,
    )
    info = bili.read_info(info_path)
    info_json = load_json(info_path)
    raw_text = bili.video_description_text(info_json, bili.raw_data_from_info(info_json))
    artifacts = bili.collect_video_artifacts(
        info_path,
        bvid,
        comment_limit=max(0, args.bili_comment_limit),
        skip_comments=args.bili_comment_limit <= 0,
    )

    base = FAVORITES_ROOT / "bilibili" / bvid
    base.mkdir(parents=True, exist_ok=True)
    files = [media_path, info_path]
    metadata_json = info_path.parent / "metadata.json"
    if metadata_json.exists():
        files.append(metadata_json)
    for key in ["description_path", "cover_path", "comments_path", "metrics_path"]:
        if artifacts.get(key):
            files.append(Path(artifacts[key]))
    write_json(
        base / "manifest.json",
        {
            "status": "success",
            "source": "single-video-to-feishu",
            "platform": "bilibili",
            "platform_item_id": bvid,
            "item_url": video_url,
            "output_folder": str(info_path.parent),
            "files": [str(path) for path in files if path],
            "download_note": note,
            "stderr_tail": str(stderr_tail or "")[-3000:],
        },
    )

    item = {
        "platform": "bilibili",
        "platform_item_id": bvid,
        "item_url": video_url,
        "title": info.get("title") or bvid,
        "raw_text": raw_text,
        "rank": 1,
        "source_name": "single-video-to-feishu",
        "favorite_url": video_url,
    }
    result = {
        "platform": "bilibili",
        "platform_item_id": bvid,
        "item_url": video_url,
        "returncode": 0,
        "seconds": round(time.perf_counter() - started, 3),
        "video_path": str(media_path),
        "metadata_path": str(info_path),
        "base": str(base),
    }
    return item, result


def download_douyin(url: str, args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    ensure_root_on_path()
    import download_douyin_latest as dy

    started = time.perf_counter()
    page_meta: dict[str, Any] = {}
    video_url = url
    aweme_id = dy.extract_aweme_id(video_url)
    if not aweme_id:
        page_meta = dy.fetch_video_metadata(video_url) or {}
        video_url = page_meta.get("page_url") or video_url
        aweme_id = dy.extract_aweme_id(video_url)
    if not aweme_id:
        raise RuntimeError("Could not resolve Douyin aweme_id. Open the short link and provide the final /video/<aweme_id> URL.")

    canonical_url = f"https://www.douyin.com/video/{aweme_id}"
    selected = dy.normalize_external_selected(
        {
            "aweme_id": aweme_id,
            "video_url": canonical_url,
            "page_metadata": page_meta,
            "source": "single-video-to-feishu",
            "selection_reason": "single_video_url",
        }
    )
    creator = {"key": ".", "name": "抖音单条视频", "url": ""}
    dy_args = SimpleNamespace(
        transcribe=args.douyin_transcribe,
        model=args.douyin_model,
        language=args.douyin_language,
        device=args.douyin_device,
        threads=args.douyin_threads,
        initial_prompt=args.douyin_initial_prompt,
        force=args.douyin_force,
    )
    manifest = dy.process_selected_video(creator, selected, FAVORITES_ROOT / "douyin", dy_args)
    metadata = load_json(manifest.get("metadata_path"))
    page_meta = metadata.get("page_metadata") or page_meta or {}
    title = selected.get("title") or page_meta.get("title") or aweme_id
    raw_text = page_meta.get("description") or page_meta.get("body_excerpt") or ""

    item = {
        "platform": "douyin",
        "platform_item_id": aweme_id,
        "item_url": canonical_url,
        "title": title,
        "raw_text": raw_text,
        "rank": 1,
        "source_name": "single-video-to-feishu",
        "favorite_url": canonical_url,
    }
    result = {
        "platform": "douyin",
        "platform_item_id": aweme_id,
        "item_url": canonical_url,
        "returncode": 0,
        "seconds": round(time.perf_counter() - started, 3),
        "video_path": manifest.get("video_path"),
        "metadata_path": manifest.get("metadata_path"),
        "base": str(FAVORITES_ROOT / "douyin" / aweme_id),
    }
    return item, result


def run_xhs_resource_pack(url: str, note_id: str, args: argparse.Namespace) -> tuple[Path, dict[str, Any], subprocess.CompletedProcess[str]]:
    if not XHS_RESOURCE_SCRIPT.exists():
        raise RuntimeError(f"xhs-video-resource-download script not found: {XHS_RESOURCE_SCRIPT}")
    base = FAVORITES_ROOT / "xiaohongshu" / note_id
    command = [
        sys.executable,
        str(XHS_RESOURCE_SCRIPT),
        url,
        "--run-dir",
        str(base),
        "--output-root",
        str(FAVORITES_ROOT / "xiaohongshu"),
        "--audio-format",
        args.xhs_audio_format,
        "--timeout",
        str(args.xhs_timeout),
        "--xhs-timeout",
        str(args.xhs_network_timeout),
    ]
    if args.xhs_downloader_dir:
        command.extend(["--downloader-dir", args.xhs_downloader_dir])
    proc = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=args.xhs_timeout + 30, check=False)
    manifest_path = base / "manifest.json"
    manifest = load_json(manifest_path) if manifest_path.exists() else {}
    if proc.returncode != 0:
        error_tail = (proc.stderr or proc.stdout or "")[-3000:]
        raise RuntimeError(f"Xiaohongshu resource download failed with code {proc.returncode}: {error_tail}")
    if manifest.get("status") != "success":
        raise RuntimeError(f"Xiaohongshu resource manifest is not successful: {base / 'manifest.json'}")
    return base, manifest, proc


def download_xiaohongshu(url: str, args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.perf_counter()
    note_id = note_id_from_xhs_url(url)
    if not note_id:
        raise RuntimeError("Xiaohongshu URL must contain /explore/<note_id> or /discovery/item/<note_id>.")
    item_url = sanitize_xhs_url(url, note_id)
    base, manifest, proc = run_xhs_resource_pack(url, note_id, args)
    title, raw_text = first_xhs_detail(manifest)
    metadata_path = manifest.get("metadata_path")
    metadata = load_json(metadata_path)
    title = title or metadata.get("title") or note_id

    item = {
        "platform": "xiaohongshu",
        "platform_item_id": note_id,
        "item_url": item_url,
        "title": title,
        "raw_text": raw_text,
        "rank": 1,
        "source_name": "single-video-to-feishu",
        "favorite_url": item_url,
    }
    result = {
        "platform": "xiaohongshu",
        "platform_item_id": note_id,
        "item_url": item_url,
        "returncode": 0,
        "seconds": round(time.perf_counter() - started, 3),
        "video_path": (manifest.get("video") or {}).get("path"),
        "metadata_path": metadata_path,
        "base": str(base),
        "stdout_tail": (proc.stdout or "")[-2000:],
    }
    return item, result


def build_manifests(
    platform: str,
    item: dict[str, Any],
    download_result: dict[str, Any],
    args: argparse.Namespace,
) -> tuple[Path, Path, Path]:
    MANIFEST_ROOT.mkdir(parents=True, exist_ok=True)
    slug = ts_slug()
    run_manifest_path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{slug}-single-video-to-feishu.json"
    if not run_manifest_path.is_absolute():
        run_manifest_path = ROOT / run_manifest_path
    favorites_manifest_path = run_manifest_path.with_name(f"{run_manifest_path.stem}-favorites-run.json")
    download_manifest_path = run_manifest_path.with_name(f"{run_manifest_path.stem}-download-run.json")

    favorites_manifest = {
        "kind": "single_video_favorites_run",
        "source": "single-video-to-feishu",
        "started_at": now_str(),
        "platform": platform,
        "items": [item],
        "new_items": [item],
        "skipped_existing": [],
        "source_manifests": [],
        "download_plan": [],
        "summary": {"items": 1, "platform": platform, "platform_item_id": item.get("platform_item_id")},
    }
    download_manifest = {
        "kind": "single_video_download_run",
        "source": "single-video-to-feishu",
        "started_at": now_str(),
        "results": [download_result],
        "summary": {
            "downloaded": 1 if download_result.get("returncode") == 0 else 0,
            "failed": 0 if download_result.get("returncode") == 0 else 1,
        },
    }
    run_manifest = {
        "kind": "single_video_to_feishu",
        "source": "single-video-to-feishu",
        "started_at": now_str(),
        "dry_run": args.dry_run,
        "no_sync": args.no_sync,
        "input_url": args.url,
        "platform": platform,
        "platform_item_id": item.get("platform_item_id"),
        "item": item,
        "download_result": download_result,
        "favorites_manifest": str(favorites_manifest_path),
        "download_manifest": str(download_manifest_path),
    }

    write_json(favorites_manifest_path, favorites_manifest)
    write_json(download_manifest_path, download_manifest)
    write_json(run_manifest_path, run_manifest)
    return run_manifest_path, favorites_manifest_path, download_manifest_path


def sync_to_feishu(favorites_manifest_path: Path, download_manifest_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    ensure_root_on_path()
    import sync_favorites_to_feishu as sync_favorites

    sync_output = Path(args.sync_output) if args.sync_output else MANIFEST_ROOT / f"{ts_slug()}-single-video-feishu-sync.json"
    if not sync_output.is_absolute():
        sync_output = ROOT / sync_output
    sync_args = SimpleNamespace(
        favorites_manifest=str(favorites_manifest_path),
        download_manifest=str(download_manifest_path),
        no_download_manifest=False,
        only_downloaded=True,
        force_paths=args.force_paths,
        output=str(sync_output),
        dry_run=args.dry_run,
    )
    return sync_favorites.sync(sync_args)


def synced_record_id(sync_result: dict[str, Any] | None) -> str | None:
    if not sync_result:
        return None
    for bucket in ("created_videos", "updated_videos"):
        for item in sync_result.get(bucket) or []:
            record_id = str(item.get("record_id") or "").strip()
            if record_id and not record_id.startswith("dry_run_"):
                return record_id
    return None


def cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ",".join(cell_text(item) for item in value)
    if isinstance(value, dict):
        if "text" in value:
            return str(value.get("text") or "")
        if "link" in value:
            return str(value.get("link") or "")
        if "url" in value:
            return str(value.get("url") or "")
        if "id" in value:
            return str(value.get("id") or "")
    return str(value)


def load_video_record(record_id: str | None = None, platform_id: str | None = None) -> dict[str, Any]:
    ensure_root_on_path()
    import download_bili_following_latest as base

    config = base.load_config()
    rows = base.list_records(config, config["tables"]["videos"]["table_id"], VIDEO_RECORD_FIELDS)
    for row in rows:
        if record_id and row.get("_record_id") == record_id:
            return row
        if platform_id and str(row.get("平台视频ID") or "") == str(platform_id):
            return row
    return {}


def transcript_path_from_row(row: dict[str, Any]) -> tuple[str | None, Path | None]:
    for field in ("清洗文案路径", "原始文案路径", "视频文案路径"):
        path = resolve_repo_path(cell_text(row.get(field)))
        if path and path.exists() and path.is_file():
            return field, path
    return None, None


def run_postprocess(record_id: str, platform: str, args: argparse.Namespace) -> dict[str, Any]:
    manifest = MANIFEST_ROOT / f"{ts_slug()}-single-video-postprocess-{record_id}.json"
    command = [
        "--record-id",
        record_id,
        "--platform",
        PLATFORM_LABELS[platform],
        "--max-videos",
        "1",
        "--model",
        args.postprocess_model,
        "--language",
        args.postprocess_language,
        "--device",
        args.postprocess_device,
        "--threads",
        str(args.postprocess_threads),
        "--manifest-output",
        str(manifest),
    ]
    if args.postprocess_max_duration_seconds is None or args.postprocess_include_long:
        command.append("--include-long")
    else:
        command.extend(["--max-duration-seconds", str(args.postprocess_max_duration_seconds)])
    if args.postprocess_ignore_source_subtitles:
        command.append("--ignore-source-subtitles")
    if args.postprocess_force:
        command.append("--force")
    if args.postprocess_force_audio:
        command.append("--force-audio")
    if args.postprocess_force_asr:
        command.append("--force-asr")
    if args.dry_run:
        command.append("--dry-run")
    return run_python_step("postprocess", ROOT / "postprocess_platform_videos.py", command, timeout=None)


def run_douyin_enrich(platform_id: str, args: argparse.Namespace) -> dict[str, Any]:
    manifest = MANIFEST_ROOT / f"{ts_slug()}-single-video-douyin-enrich-{platform_id}.json"
    command = ["--aweme-id", platform_id, "--manifest-output", str(manifest)]
    if args.enrich_overwrite:
        command.append("--overwrite")
    if args.dry_run:
        command.append("--dry-run")
    return run_python_step("douyin_enrich", ROOT / "enrich_douyin_feishu.py", command, timeout=None)


def curation_records(payload: dict[str, Any]) -> dict[str, Any]:
    records = payload.get("records") if isinstance(payload, dict) else None
    if isinstance(records, dict):
        return records
    return payload if isinstance(payload, dict) else {}


def curation_readable_text(curation: dict[str, Any]) -> str:
    parts: list[str] = []
    for section in curation.get("readable_sections") or []:
        if isinstance(section, str):
            parts.append(section)
            continue
        if not isinstance(section, dict):
            continue
        heading = str(section.get("heading") or "").strip()
        if heading:
            parts.append(heading)
        paragraphs = section.get("paragraphs") or section.get("content") or []
        if isinstance(paragraphs, str):
            paragraphs = [paragraphs]
        parts.extend(str(item).strip() for item in paragraphs if str(item).strip())
    return "\n".join(parts)


def validate_curation_file(path: Path, record_id: str, platform_id: str, transcript_path: Path | None) -> dict[str, Any]:
    payload = load_json(path)
    records = curation_records(payload)
    curation = records.get(record_id) or records.get(str(platform_id))
    if not isinstance(curation, dict):
        raise RuntimeError(f"curation file must contain a record for {record_id} or {platform_id}: {path}")
    sections = curation.get("readable_sections")
    if not isinstance(sections, list) or not sections:
        raise RuntimeError(f"curation for {record_id} must include non-empty readable_sections: {path}")
    readable = curation_readable_text(curation)
    warnings = []
    if not compact_text(readable):
        raise RuntimeError(f"curation for {record_id} has empty readable text: {path}")
    for marker in ("作者认为", "作者说", "作者表示"):
        count = readable.count(marker)
        if count:
            warnings.append(f"readable text contains {marker} x{count}; check for summary voice")
    ratio = None
    if transcript_path and transcript_path.exists():
        original_len = len(compact_text(read_text(transcript_path)))
        readable_len = len(compact_text(readable))
        ratio = round(readable_len / original_len, 3) if original_len else None
        if ratio is not None and ratio < 0.5:
            warnings.append("readable/original compact length ratio is below 0.5; verify this is not summary-like")
    return {
        "path": str(path),
        "record_key": record_id if record_id in records else str(platform_id),
        "sections": len(sections),
        "readable_original_ratio": ratio,
        "warnings": warnings,
    }


def write_curation_request(record_id: str, platform_id: str, row: dict[str, Any], transcript_field: str, transcript_path: Path) -> Path:
    path = MANIFEST_ROOT / f"{ts_slug()}-single-video-curation-request-{record_id}.json"
    suggested = MANIFEST_ROOT / f"{datetime.now().strftime('%Y%m%d')}-single-video-transcript-curation-{record_id}.json"
    payload = {
        "kind": "video_transcript_curation_request",
        "required_skill": "video-transcript-doc-writer",
        "record_id": record_id,
        "platform_video_id": platform_id,
        "video_title": row.get("视频标题"),
        "platform": row.get("平台"),
        "creator": row.get("关联博主"),
        "video_url": row.get("视频链接"),
        "content_summary": row.get("内容摘要"),
        "key_points": row.get("关键要点"),
        "source_transcript_field": transcript_field,
        "source_transcript_path": str(transcript_path),
        "existing_doc_url": row.get("视频口播稿"),
        "suggested_curation_file": str(suggested),
        "instructions": [
            "Load the video-transcript-doc-writer skill.",
            "Read source_transcript_path directly.",
            "Write a curation JSON using {'records': {record_id: {'quality_note': ..., 'readable_sections': [...]}}}.",
            "Rerun publish_transcript_docs_to_feishu.py with --record-id and --curation-file, then verify the Base row.",
        ],
    }
    return write_json(path, payload)


def run_transcript_doc_publish(record_id: str, platform_id: str, row: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    transcript_field, transcript_path = transcript_path_from_row(row)
    if not transcript_path:
        return {"status": "skipped", "reason": "missing_local_transcript"}
    if not args.curation_file:
        request_path = write_curation_request(record_id, platform_id, row, transcript_field or "", transcript_path)
        return {
            "status": "pending_curation",
            "reason": "missing_curation_file",
            "required_skill": "video-transcript-doc-writer",
            "curation_request": str(request_path),
        }

    curation_path = resolve_repo_path(args.curation_file)
    if not curation_path or not curation_path.exists():
        raise RuntimeError(f"curation file not found: {args.curation_file}")
    curation_check = validate_curation_file(curation_path, record_id, platform_id, transcript_path)
    manifest = MANIFEST_ROOT / f"{ts_slug()}-single-video-transcript-doc-{record_id}.json"
    command = [
        "--record-id",
        record_id,
        "--curation-file",
        str(curation_path),
        "--manifest-output",
        str(manifest),
    ]
    if args.doc_update_existing:
        command.append("--update-existing")
    if args.doc_overwrite:
        command.append("--overwrite")
    if args.doc_parent_token:
        command.extend(["--parent-token", args.doc_parent_token])
    if args.doc_parent_position:
        command.extend(["--parent-position", args.doc_parent_position])
    if args.dry_run:
        command.append("--dry-run")
    result = run_python_step("transcript_doc", ROOT / "publish_transcript_docs_to_feishu.py", command, timeout=None)
    result["manifest_path"] = str(manifest)
    published_manifest = load_json(manifest)
    if published_manifest.get("summary"):
        result["summary"] = published_manifest["summary"]
    result["curation_check"] = curation_check
    return result


def verify_record(record_id: str, platform: str, expected_doc: bool, expected_enrich: bool) -> dict[str, Any]:
    row = load_video_record(record_id=record_id)
    if not row:
        return {"ok": False, "record_id": record_id, "error": "record not found"}
    transcript_field, transcript_path = transcript_path_from_row(row)
    checks = {
        "video_downloaded": "已下载" in cell_text(row.get("视频下载状态")),
        "video_path_exists": bool(resolve_repo_path(cell_text(row.get("视频文件路径"))) and resolve_repo_path(cell_text(row.get("视频文件路径"))).exists()),
        "metadata_path_exists": bool(resolve_repo_path(cell_text(row.get("元数据文件路径"))) and resolve_repo_path(cell_text(row.get("元数据文件路径"))).exists()),
        "transcript_state": cell_text(row.get("转写状态")),
        "transcript_path_exists": bool(transcript_path),
        "transcript_field": transcript_field,
        "content_summary_present": bool(cell_text(row.get("内容摘要")).strip()),
        "key_points_present": bool(cell_text(row.get("关键要点")).strip()),
        "doc_url_present": bool(cell_text(row.get("视频口播稿")).strip()),
    }
    required = ["video_downloaded", "video_path_exists", "metadata_path_exists"]
    if "已转写" in checks["transcript_state"]:
        required.append("transcript_path_exists")
    if expected_enrich:
        required.extend(["content_summary_present", "key_points_present"])
    if expected_doc:
        required.append("doc_url_present")
    ok = all(bool(checks.get(name)) for name in required)
    return {
        "ok": ok,
        "record_id": record_id,
        "platform": platform,
        "platform_video_id": row.get("平台视频ID"),
        "required_checks": required,
        "checks": checks,
    }


def update_run_manifest(path: Path, patch: dict[str, Any]) -> None:
    payload = load_json(path)
    payload.update(patch)
    payload["ended_at"] = now_str()
    write_json(path, payload)


def resume_transcript_doc(args: argparse.Namespace) -> int:
    run_manifest_path = resolve_repo_path(args.resume_run_manifest)
    if not run_manifest_path or not run_manifest_path.exists():
        raise RuntimeError(f"resume run manifest not found: {args.resume_run_manifest}")
    run_manifest = load_json(run_manifest_path)
    platform = str(run_manifest.get("platform") or "")
    platform_id = str(run_manifest.get("platform_item_id") or (run_manifest.get("item") or {}).get("platform_item_id") or "")
    record_id = str(run_manifest.get("record_id") or "").strip() or synced_record_id(run_manifest.get("sync_result"))
    if not record_id:
        raise RuntimeError(f"resume run manifest has no record_id: {run_manifest_path}")
    if not platform_id:
        row_by_id = load_video_record(record_id=record_id)
        platform_id = str(row_by_id.get("平台视频ID") or "")
    if not platform_id:
        raise RuntimeError(f"could not resolve platform video id for record {record_id}")

    row = load_video_record(record_id=record_id, platform_id=platform_id)
    if not row:
        raise RuntimeError(f"Feishu video record not found for resume: {record_id} / {platform_id}")

    transcript_doc_result = run_transcript_doc_publish(record_id, platform_id, row, args)
    verification = None if args.no_verify else verify_record(
        record_id,
        platform,
        expected_doc=bool(transcript_doc_result and transcript_doc_result.get("name") == "transcript_doc"),
        expected_enrich=False,
    )
    patch = {
        "resume_transcript_doc_result": transcript_doc_result,
        "resume_verification": verification,
        "summary": {
            **(run_manifest.get("summary") or {}),
            "transcript_doc": (transcript_doc_result or {}).get("summary") or (transcript_doc_result or {}).get("status"),
            "verification_ok": (verification or {}).get("ok"),
        },
    }
    update_run_manifest(run_manifest_path, patch)
    print(
        json.dumps(
            {
                "run_manifest": str(run_manifest_path),
                "transcript_doc_manifest": (transcript_doc_result or {}).get("manifest_path"),
                "curation_request": (transcript_doc_result or {}).get("curation_request"),
                "verification": verification,
                "summary": patch["summary"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Add one Bilibili, Douyin, or Xiaohongshu video URL to Feishu 视频.")
    parser.add_argument("url", nargs="?", help="Single video URL.")
    parser.add_argument("--platform", choices=("auto", "bilibili", "douyin", "xiaohongshu"), default="auto")
    parser.add_argument("--resume-run-manifest", help="Resume a previous single-video run after creating curation JSON; skips download/sync/postprocess/enrich.")
    parser.add_argument("--dry-run", action="store_true", help="Download locally and plan Feishu writes without changing Feishu.")
    parser.add_argument("--no-sync", action="store_true", help="Only write local artifacts and manifests; do not call Feishu sync.")
    parser.add_argument("--force-paths", action="store_true", help="Backfill/overwrite local path fields on an existing Feishu video row.")
    parser.add_argument("--manifest-output", help="Main run manifest path.")
    parser.add_argument("--sync-output", help="Feishu sync manifest path.")
    parser.add_argument("--no-postprocess", action="store_true", help="Skip post-download audio/transcript postprocess.")
    parser.add_argument("--postprocess-model", default="large-v3-turbo")
    parser.add_argument("--postprocess-language", default="zh")
    parser.add_argument("--postprocess-device", default="cuda")
    parser.add_argument("--postprocess-threads", type=int, default=4)
    parser.add_argument("--postprocess-max-duration-seconds", type=int, default=60 * 60)
    parser.add_argument("--postprocess-include-long", action="store_true", help="Allow ASR for videos longer than the max-duration safety cap.")
    parser.add_argument("--postprocess-ignore-source-subtitles", action="store_true")
    parser.add_argument("--postprocess-force", action="store_true")
    parser.add_argument("--postprocess-force-audio", action="store_true")
    parser.add_argument("--postprocess-force-asr", action="store_true")
    parser.add_argument("--no-enrich", action="store_true", help="Skip platform-specific Feishu enrichment after postprocess.")
    parser.add_argument("--enrich-overwrite", action="store_true", help="Overwrite existing enrichment fields when supported.")
    parser.add_argument("--curation-file", help="Curation JSON generated by the video-transcript-doc-writer skill.")
    parser.add_argument("--no-publish-doc", action="store_true", help="Skip transcript doc creation/update.")
    parser.add_argument("--doc-update-existing", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--doc-overwrite", action="store_true")
    parser.add_argument("--doc-parent-token")
    parser.add_argument("--doc-parent-position")
    parser.add_argument("--no-verify", action="store_true", help="Skip final Feishu row readback verification.")
    parser.add_argument("--bili-retries", type=int, default=1)
    parser.add_argument("--bili-no-cookies", action="store_true")
    parser.add_argument("--bili-comment-limit", type=int, default=0, help="Fetch up to N top-level Bilibili comments locally. Default skips comments.")
    parser.add_argument("--douyin-transcribe", action="store_true", help="Run Whisper after Douyin download.")
    parser.add_argument("--douyin-model", default="large-v3-turbo")
    parser.add_argument("--douyin-language", default="zh")
    parser.add_argument("--douyin-device", default="cuda")
    parser.add_argument("--douyin-threads", type=int, default=4)
    parser.add_argument("--douyin-initial-prompt", default="")
    parser.add_argument("--douyin-force", action="store_true")
    parser.add_argument("--xhs-downloader-dir", help="Override JoeanAmier/XHS-Downloader path.")
    parser.add_argument("--xhs-timeout", type=int, default=180)
    parser.add_argument("--xhs-network-timeout", type=int, default=10)
    parser.add_argument("--xhs-audio-format", choices=("m4a", "mp3", "wav"), default="m4a")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.resume_run_manifest:
        try:
            return resume_transcript_doc(args)
        except Exception as exc:
            failure_path = MANIFEST_ROOT / f"{ts_slug()}-single-video-resume-failure.json"
            write_json(
                failure_path,
                {
                    "kind": "single_video_to_feishu_resume_failure",
                    "resume_run_manifest": args.resume_run_manifest,
                    "dry_run": args.dry_run,
                    "error": str(exc),
                    "ended_at": now_str(),
                },
            )
            print(f"[ERROR] {exc}", file=sys.stderr)
            print(json.dumps({"failure_manifest": str(failure_path)}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1

    if not args.url:
        print("[ERROR] url is required unless --resume-run-manifest is used", file=sys.stderr)
        return 2
    args.url = str(args.url).strip()
    platform = detect_platform(args.url, args.platform)
    try:
        if platform == "bilibili":
            item, download_result = download_bilibili(args.url, args)
        elif platform == "douyin":
            item, download_result = download_douyin(args.url, args)
        elif platform == "xiaohongshu":
            item, download_result = download_xiaohongshu(args.url, args)
        else:
            raise RuntimeError(f"Unsupported platform: {platform}")

        run_manifest_path, favorites_manifest_path, download_manifest_path = build_manifests(platform, item, download_result, args)
        sync_result = None
        if not args.no_sync:
            sync_result = sync_to_feishu(favorites_manifest_path, download_manifest_path, args)

        record_id = synced_record_id(sync_result)
        postprocess_result: dict[str, Any] | None = None
        enrich_result: dict[str, Any] | None = None
        transcript_doc_result: dict[str, Any] | None = None
        verification: dict[str, Any] | None = None
        followup_skips: list[dict[str, Any]] = []

        if args.no_sync:
            followup_skips.append({"stage": "postprocess/enrich/doc/verify", "reason": "no_sync"})
        elif args.dry_run:
            followup_skips.append({"stage": "postprocess/enrich/doc/verify", "reason": "dry_run_no_real_record"})
        elif not record_id:
            followup_skips.append({"stage": "postprocess/enrich/doc/verify", "reason": "missing_synced_record_id"})
        else:
            if args.no_postprocess:
                followup_skips.append({"stage": "postprocess", "reason": "no_postprocess"})
            else:
                postprocess_result = run_postprocess(record_id, platform, args)

            row = load_video_record(record_id=record_id)
            transcript_field, transcript_path = transcript_path_from_row(row)
            has_transcript = bool(transcript_path)

            if platform == "douyin" and not args.no_enrich:
                if has_transcript:
                    enrich_result = run_douyin_enrich(str(item.get("platform_item_id") or ""), args)
                    row = load_video_record(record_id=record_id)
                    transcript_field, transcript_path = transcript_path_from_row(row)
                    has_transcript = bool(transcript_path)
                else:
                    followup_skips.append({"stage": "douyin_enrich", "reason": "missing_local_transcript"})
            elif platform == "douyin" and args.no_enrich:
                followup_skips.append({"stage": "douyin_enrich", "reason": "no_enrich"})

            if args.no_publish_doc:
                followup_skips.append({"stage": "transcript_doc", "reason": "no_publish_doc"})
            elif has_transcript:
                transcript_doc_result = run_transcript_doc_publish(
                    record_id,
                    str(item.get("platform_item_id") or ""),
                    row,
                    args,
                )
            else:
                followup_skips.append({"stage": "transcript_doc", "reason": "missing_local_transcript"})

            if args.no_verify:
                followup_skips.append({"stage": "verify", "reason": "no_verify"})
            else:
                verification = verify_record(
                    record_id,
                    platform,
                    expected_doc=bool(transcript_doc_result and transcript_doc_result.get("name") == "transcript_doc"),
                    expected_enrich=bool(enrich_result),
                )

        summary = {
            "platform": platform,
            "platform_item_id": item.get("platform_item_id"),
            "record_id": record_id,
            "downloaded": download_result.get("returncode") == 0,
            "created_videos": (sync_result or {}).get("summary", {}).get("created_videos"),
            "updated_videos": (sync_result or {}).get("summary", {}).get("updated_videos"),
            "skipped_items": (sync_result or {}).get("summary", {}).get("skipped_items"),
            "postprocess": (postprocess_result or {}).get("summary") or ("skipped" if args.no_postprocess else None),
            "douyin_enrich": (enrich_result or {}).get("summary") or ("skipped" if args.no_enrich or platform != "douyin" else None),
            "transcript_doc": (transcript_doc_result or {}).get("summary")
            or (transcript_doc_result or {}).get("status")
            or ("skipped" if args.no_publish_doc else None),
            "verification_ok": (verification or {}).get("ok"),
        }
        update_run_manifest(
            run_manifest_path,
            {
                "sync_manifest": (sync_result or {}).get("manifest_path"),
                "sync_result": sync_result,
                "record_id": record_id,
                "postprocess_result": postprocess_result,
                "douyin_enrich_result": enrich_result,
                "transcript_doc_result": transcript_doc_result,
                "verification": verification,
                "followup_skips": followup_skips,
                "summary": summary,
            },
        )
        print(
            json.dumps(
                {
                    "run_manifest": str(run_manifest_path),
                    "favorites_manifest": str(favorites_manifest_path),
                    "download_manifest": str(download_manifest_path),
                    "sync_manifest": (sync_result or {}).get("manifest_path"),
                    "postprocess_manifest": (postprocess_result or {}).get("manifest_path"),
                    "douyin_enrich_manifest": (enrich_result or {}).get("manifest_path"),
                    "transcript_doc_manifest": (transcript_doc_result or {}).get("manifest_path"),
                    "curation_request": (transcript_doc_result or {}).get("curation_request"),
                    "verification": verification,
                    "summary": summary,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except Exception as exc:
        failure_path = MANIFEST_ROOT / f"{ts_slug()}-single-video-to-feishu-failure.json"
        write_json(
            failure_path,
            {
                "kind": "single_video_to_feishu_failure",
                "input_url": args.url,
                "platform": platform,
                "dry_run": args.dry_run,
                "error": str(exc),
                "ended_at": now_str(),
            },
        )
        print(f"[ERROR] {exc}", file=sys.stderr)
        print(json.dumps({"failure_manifest": str(failure_path)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
