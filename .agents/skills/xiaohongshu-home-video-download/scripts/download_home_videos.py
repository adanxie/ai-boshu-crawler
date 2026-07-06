#!/usr/bin/env python3
"""Download the latest Xiaohongshu profile video notes into project artifacts."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from playwright.sync_api import sync_playwright


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
ROOT = SKILL_DIR.parents[2]
LINK_SCRIPT = ROOT / ".agents" / "skills" / "xhs-video-links" / "scripts" / "get_xhs_video_links.py"
RESOURCE_SCRIPT = (
    ROOT
    / ".agents"
    / "skills"
    / "xhs-video-resource-download"
    / "scripts"
    / "download_resource_pack.py"
)
DEFAULT_OUT_ROOT = ROOT / "downloads" / "xiaohongshu"
MANIFEST_ROOT = ROOT / "downloads" / "manifests"

NOTE_URL_RE = re.compile(r"(?:/explore/|/discovery/item/|/search_result/)([0-9a-fA-F]{16,32})")
USER_URL_RE = re.compile(r"xiaohongshu\.com/user/profile/([^/?#\s)\]]+)", re.I)


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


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


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def safe_name(value: str, max_len: int = 80) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned or "untitled")[:max_len]


def compact_key(value: str) -> str:
    cleaned = safe_name(value, max_len=72).lower()
    cleaned = re.sub(r"[^a-z0-9_.-]+", "_", cleaned)
    return cleaned.strip("._-") or "xiaohongshu_creator"


def note_id_from_url(value: str) -> str:
    match = NOTE_URL_RE.search(str(value or ""))
    return match.group(1) if match else ""


def extract_plain_url(value: str) -> str:
    text = str(value or "").replace("&amp;", "&").strip()
    match = re.search(r"https?://[^\s)\]]+", text)
    return match.group(0).rstrip(").,，。") if match else text


def extract_xhs_user_id(value: str) -> str:
    match = USER_URL_RE.search(str(value or ""))
    return match.group(1) if match else ""


def normalize_profile_url(value: str) -> tuple[str, str]:
    url = extract_plain_url(value)
    user_id = extract_xhs_user_id(url)
    if not user_id:
        user_id = str(value or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{16,32}", user_id):
        raise RuntimeError(f"Xiaohongshu profile must be /user/profile/<user_id>: {redact_text(value)}")
    if "xiaohongshu.com/user/profile/" in url:
        return user_id, url
    return user_id, f"https://www.xiaohongshu.com/user/profile/{user_id}"


def note_created_at_ms(note_id: str) -> int | None:
    if not re.match(r"^[0-9a-fA-F]{8}", note_id or ""):
        return None
    seconds = int(note_id[:8], 16)
    ms = seconds * 1000
    min_ms = int(datetime(2013, 1, 1).timestamp() * 1000)
    max_ms = int(datetime.now().timestamp() * 1000) + 86400 * 1000
    return ms if min_ms <= ms <= max_ms else None


def note_created_at_iso(note_id: str) -> str | None:
    ms = note_created_at_ms(note_id)
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000).isoformat()


def load_link_module():
    if not LINK_SCRIPT.exists():
        raise FileNotFoundError(f"xhs-video-links script not found: {LINK_SCRIPT}")
    spec = importlib.util.spec_from_file_location("xhs_video_links", LINK_SCRIPT)
    if not spec or not spec.loader:
        raise RuntimeError(f"Could not load xhs-video-links script: {LINK_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def collect_profile_candidates(page, profile_url: str, profile_limit: int) -> list[dict[str, Any]]:
    page.goto(profile_url, wait_until="domcontentloaded")
    page.wait_for_selector("a[href*='/explore/'],a[href*='/discovery/item/']", state="attached", timeout=30000)
    page.wait_for_timeout(1800)
    page.evaluate("window.scrollTo(0, 0)")
    payload = page.evaluate(
        """
        () => {
            const noteRe = /(?:\\/explore\\/|\\/discovery\\/item\\/|\\/search_result\\/)([0-9a-fA-F]{16,32})/;
            const absolutize = (href) => {
                try { return new URL(href, location.href).toString(); } catch { return ""; }
            };
            const rootOf = (anchor) => {
                let node = anchor;
                for (let i = 0; i < 8 && node; i += 1) {
                    const text = (node.innerText || "").trim();
                    const links = node.querySelectorAll?.('a[href*="/explore/"],a[href*="/discovery/item/"]').length || 0;
                    if (text.length > 3 && links <= 4) return node;
                    node = node.parentElement;
                }
                return anchor;
            };
            const imgSrc = (root) => {
                const img = root?.querySelector?.("img");
                if (!img) return "";
                const srcset = img.getAttribute("srcset") || "";
                return img.currentSrc || img.src || img.getAttribute("data-src") || srcset.split(/[ ,]/)[0] || "";
            };
            const out = [];
            const seen = new Set();
            for (const anchor of document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]')) {
                const href = anchor.href || anchor.getAttribute("href") || "";
                const match = href.match(noteRe);
                if (!match || seen.has(match[1])) continue;
                seen.add(match[1]);
                const root = rootOf(anchor);
                const rawText = (root?.innerText || anchor.innerText || anchor.getAttribute("aria-label") || "").trim();
                const html = root?.innerHTML || "";
                const rect = anchor.getBoundingClientRect();
                out.push({
                    note_id: match[1],
                    note_url: absolutize(href),
                    title: anchor.getAttribute("title") || anchor.getAttribute("aria-label") || rawText.split("\\n").find(Boolean) || "",
                    raw_text: rawText,
                    cover_url: imgSrc(root || anchor),
                    video_marker: /视频|播放|play|video/i.test(rawText + " " + html),
                    is_pinned: /(^|\\n|\\s)(置顶|Pinned)(\\n|\\s|$)/i.test(rawText),
                    top: Math.round(rect.top + window.scrollY),
                    left: Math.round(rect.left + window.scrollX),
                });
            }
            return out.sort((a, b) => a.top - b.top || a.left - b.left);
        }
        """
    )
    candidates: list[dict[str, Any]] = []
    for index, item in enumerate(payload or [], start=1):
        note_id = str(item.get("note_id") or "").strip()
        if not note_id:
            continue
        candidates.append(
            {
                "profile_rank": index,
                "note_id": note_id,
                "note_url": urljoin(page.url, str(item.get("note_url") or "")),
                "title": str(item.get("title") or "").strip(),
                "raw_text": str(item.get("raw_text") or "").strip(),
                "cover_url": sanitize_url_for_manifest(str(item.get("cover_url") or "")),
                "video_marker": bool(item.get("video_marker")),
                "is_pinned": bool(item.get("is_pinned")),
                "inferred_created_at": note_created_at_iso(note_id),
                "created_at_ms": note_created_at_ms(note_id) or 0,
            }
        )
    return candidates[:profile_limit]


def order_candidates(candidates: list[dict[str, Any]], *, profile_order: bool) -> list[dict[str, Any]]:
    pool = list(candidates)
    if profile_order:
        return pool
    return sorted(pool, key=lambda item: (item.get("created_at_ms") or 0, -(item.get("profile_rank") or 0)), reverse=True)


def collect_candidates(args: argparse.Namespace, profile_url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    link_module = load_link_module()
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(link_module.resolve_cdp_url(args.cdp_url))
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            raw = collect_profile_candidates(page, profile_url, args.profile_limit)
            ordered = order_candidates(raw, profile_order=args.profile_order)
            start = args.index - 1
            selected = ordered[start:] if args.fill_count else ordered[start : start + args.count]
            if not args.no_verify_click and selected:
                verified_links = link_module.verify_links_by_click(page, [item["note_url"] for item in selected])
                verified_by_id = {note_id_from_url(link): link for link in verified_links}
                for item in selected:
                    verified_link = verified_by_id.get(item["note_id"])
                    item["download_url"] = verified_link or item["note_url"]
                    item["note_url"] = sanitize_url_for_manifest(item["download_url"])
                    item["link_verification"] = (
                        "click"
                        if verified_link and (verified_link != item["note_url"] or "xsec_" in verified_link)
                        else "dom_fallback_after_click"
                    )
            else:
                for item in selected:
                    item["download_url"] = item["note_url"]
                    item["note_url"] = sanitize_url_for_manifest(item["note_url"])
                    item["link_verification"] = "dom"
            return selected, ordered[: min(len(ordered), args.profile_limit)]
        finally:
            page.close()


def list_media_files(note_dir: Path) -> list[dict[str, Any]]:
    suffixes = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".m4a", ".mp3", ".wav", ".jpg", ".jpeg", ".png", ".webp", ".avif"}
    files = []
    if not note_dir.exists():
        return files
    for path in sorted(note_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in suffixes:
            continue
        stat = path.stat()
        media_type = "file"
        if path.suffix.lower() in {".mp4", ".m4v", ".mov", ".webm", ".mkv"}:
            media_type = "video"
        elif path.suffix.lower() in {".m4a", ".mp3", ".wav"}:
            media_type = "audio"
        elif path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".avif"}:
            media_type = "cover"
        files.append(
            {
                "type": media_type,
                "name": path.name,
                "path": str(path),
                "relative_path": path.relative_to(note_dir).as_posix(),
                "size_bytes": stat.st_size,
            }
        )
    return files


def first_media_path(media_files: list[dict[str, Any]], media_type: str) -> str | None:
    for item in media_files:
        if item.get("type") == media_type:
            return str(item.get("path") or "")
    return None


def first_xhs_detail_record(xhs_detail_path: Path) -> dict[str, Any] | None:
    if not xhs_detail_path.exists():
        return None
    payload = read_json(xhs_detail_path)
    records = payload.get("records") or []
    for record in records:
        if isinstance(record, dict) and record:
            return record
    return None


def write_note_artifacts(
    note_dir: Path,
    profile_input: str,
    candidate: dict[str, Any],
    *,
    resource_manifest: dict[str, Any] | None,
    selection_candidates: list[dict[str, Any]],
) -> tuple[Path, Path, dict[str, Any]]:
    note_dir.mkdir(parents=True, exist_ok=True)
    resource_manifest_path = note_dir / "manifest.json"
    xhs_detail_path = note_dir / "xhs_detail.json"
    detail = first_xhs_detail_record(xhs_detail_path)
    video_copy = ((resource_manifest or {}).get("xhs_detail") or {}).get("video_copy") or {}
    title = str(video_copy.get("title") or (detail or {}).get("作品标题") or candidate.get("title") or "").strip()
    content = str(video_copy.get("description") or (detail or {}).get("作品描述") or candidate.get("raw_text") or "").strip()
    tags = video_copy.get("tags") or (detail or {}).get("作品标签") or ""
    media_files = list_media_files(note_dir)
    content_path = note_dir / "note-content.txt"
    pieces = [piece for piece in [title, content, str(tags or "").strip()] if piece]
    write_text(content_path, "\n\n".join(pieces).strip() + ("\n" if pieces else ""))
    snapshot = {
        "source": "xiaohongshu-home-video-download",
        "captured_at": datetime.now().isoformat(),
        "profile_input": sanitize_url_for_manifest(profile_input),
        "note_id": candidate["note_id"],
        "note_url": sanitize_url_for_manifest(candidate.get("note_url") or ""),
        "selected_index": candidate.get("selected_index"),
        "selected_profile_rank": candidate.get("profile_rank"),
        "selection_strategy": candidate.get("selection_strategy"),
        "inferred_created_at": candidate.get("inferred_created_at"),
        "type": "video" if first_media_path(media_files, "video") else "unknown",
        "title": title,
        "author": (detail or {}).get("作者昵称") or (detail or {}).get("作者") or "",
        "content": content,
        "tags": tags,
        "metrics": {
            "likes": (detail or {}).get("点赞数量"),
            "collects": (detail or {}).get("收藏数量"),
            "comments": (detail or {}).get("评论数量"),
            "shares": (detail or {}).get("分享数量"),
        },
        "media_files": media_files,
        "resource_pack_manifest": str(resource_manifest_path) if resource_manifest_path.exists() else None,
        "selection_candidates": [
            {
                "selection_rank": index + 1,
                "profile_rank": item.get("profile_rank"),
                "id": item.get("note_id"),
                "title": item.get("title") or "",
                "video_marker": bool(item.get("video_marker")),
                "is_pinned": bool(item.get("is_pinned")),
                "inferred_created_at": item.get("inferred_created_at"),
                "note_url": sanitize_url_for_manifest(item.get("note_url") or ""),
            }
            for index, item in enumerate(selection_candidates[:10])
        ],
    }
    snapshot_file = note_dir / "note-snapshot.json"
    write_json(snapshot_file, snapshot)
    return snapshot_file, content_path, snapshot


def command_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def run_resource_download(
    candidate: dict[str, Any],
    note_dir: Path,
    creator_root: Path,
    args: argparse.Namespace,
) -> dict[str, Any]:
    command = [
        sys.executable,
        str(RESOURCE_SCRIPT),
        candidate["download_url"],
        "--run-dir",
        str(note_dir),
        "--output-root",
        str(creator_root),
        "--audio-format",
        args.audio_format,
        "--timeout",
        str(args.timeout),
        "--xhs-timeout",
        str(args.xhs_timeout),
    ]
    if args.downloader_dir:
        command.extend(["--downloader-dir", str(args.downloader_dir)])
    if args.proxy:
        command.extend(["--proxy", args.proxy])
    completed = subprocess.run(
        command,
        cwd=str(ROOT),
        env=command_env(),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=args.timeout + 30,
    )
    result = {
        "command": [redact_text(part) for part in command],
        "returncode": completed.returncode,
        "stdout_tail": redact_text(completed.stdout[-3000:]),
        "stderr_tail": redact_text(completed.stderr[-3000:]),
    }
    manifest_path = note_dir / "manifest.json"
    if manifest_path.exists():
        result["manifest"] = read_json(manifest_path)
    return result


def build_creator(profile_url: str, user_id: str, args: argparse.Namespace) -> dict[str, Any]:
    key = args.creator_key or compact_key(f"xhs_{user_id}")
    return {
        "key": key,
        "name": args.creator_name or "小红书博主",
        "url": sanitize_url_for_manifest(profile_url),
        "user_id": user_id,
        "record_id": None,
        "source": "direct",
        "platform": "xiaohongshu",
    }


def build_entry(
    creator: dict[str, Any],
    index: int,
    candidate: dict[str, Any],
    note_dir: Path,
    snapshot_file: Path,
    content_path: Path,
    snapshot: dict[str, Any],
    *,
    dry_run: bool,
    resource_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    media_files = snapshot.get("media_files") or []
    resource_manifest = (resource_result or {}).get("manifest") or {}
    canonical_video_path = (resource_manifest.get("video") or {}).get("path") or first_media_path(media_files, "video")
    canonical_audio_path = (resource_manifest.get("audio") or {}).get("path") or first_media_path(media_files, "audio")
    entry = {
        "creator": creator,
        "index": index,
        "selected_index": candidate.get("selected_index"),
        "note_id": candidate["note_id"],
        "title": snapshot.get("title") or candidate.get("title") or "",
        "note_url": sanitize_url_for_manifest(candidate.get("note_url") or ""),
        "note_dir": str(note_dir),
        "creator_output_root": str(note_dir.parent),
        "snapshot_file": str(snapshot_file),
        "content_path": str(content_path),
        "video_path": canonical_video_path,
        "audio_path": canonical_audio_path,
        "cover_path": first_media_path(media_files, "cover"),
        "metadata_path": resource_manifest.get("metadata_path") or str(note_dir / "metadata.json"),
        "xhs_detail_path": resource_manifest.get("xhs_detail_path") or str(note_dir / "xhs_detail.json"),
        "resource_pack_manifest": str(note_dir / "manifest.json") if (note_dir / "manifest.json").exists() else None,
        "media_files": [item.get("path") for item in media_files if item.get("path")],
        "media_files_count": len(media_files),
        "inferred_created_at": candidate.get("inferred_created_at"),
        "selection_strategy": candidate.get("selection_strategy"),
        "selected_profile_rank": candidate.get("profile_rank"),
        "link_verification": candidate.get("link_verification"),
        "dry_run": dry_run,
    }
    if resource_result:
        entry["resource_status"] = (resource_result.get("manifest") or {}).get("status")
    return entry


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download latest one or three Xiaohongshu profile video notes into project-shaped artifacts.",
    )
    parser.add_argument("profile", help="Xiaohongshu profile URL or user id")
    parser.add_argument("--count", type=int, default=1, help="Number of videos to download, usually 1 or 3.")
    parser.add_argument("--index", type=int, default=1, help="Start from the nth selected latest candidate.")
    parser.add_argument("--profile-limit", "--limit", dest="profile_limit", type=int, default=20)
    parser.add_argument("--profile-order", action="store_true", help="Use raw profile order instead of note-id timestamp sorting.")
    parser.add_argument("--output-root", default=str(DEFAULT_OUT_ROOT), help="Root containing creator folders.")
    parser.add_argument("--creator-output-root", "--output", dest="creator_output_root", help="Exact creator folder for note directories.")
    parser.add_argument("--creator-key", help="Creator key folder under --output-root.")
    parser.add_argument("--creator-name", help="Creator name recorded in the manifest.")
    parser.add_argument("--manifest-output", help="Project latest-download manifest path.")
    parser.add_argument("--skip-download", "--dry-run", dest="dry_run", action="store_true", help="Write snapshots only.")
    parser.add_argument(
        "--fill-count",
        action="store_true",
        help="Keep trying later candidates after failures until --count successful videos are produced.",
    )
    parser.add_argument("--cdp-url", help="Chrome DevTools HTTP or websocket URL.")
    parser.add_argument("--no-verify-click", action="store_true", help="Do not click profile cards to capture current note URLs.")
    parser.add_argument("--downloader-dir", type=Path, help="Path to JoeanAmier/XHS-Downloader.")
    parser.add_argument("--audio-format", choices=("m4a", "mp3", "wav"), default="m4a")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--xhs-timeout", type=int, default=10)
    parser.add_argument("--proxy", help="Optional proxy for XHS-Downloader. Do not use this for cookies.")
    parser.add_argument("--emit-single-summary", action="store_true", help="Print only the first selected item summary for legacy callers.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.count < 1:
        raise RuntimeError("--count must be >= 1")
    if args.index < 1:
        raise RuntimeError("--index must be >= 1")
    if args.profile_limit < args.index:
        raise RuntimeError("--profile-limit must be >= --index")
    if not RESOURCE_SCRIPT.exists():
        raise FileNotFoundError(f"xhs-video-resource-download script not found: {RESOURCE_SCRIPT}")

    started_at = now_str()
    user_id, profile_url = normalize_profile_url(args.profile)
    creator = build_creator(profile_url, user_id, args)
    if args.creator_output_root:
        creator_root = Path(args.creator_output_root)
        if not creator_root.is_absolute():
            creator_root = ROOT / creator_root
    else:
        output_root = Path(args.output_root)
        if not output_root.is_absolute():
            output_root = ROOT / output_root
        creator_root = output_root / creator["key"]
    creator_root.mkdir(parents=True, exist_ok=True)

    selected_candidates, selection_candidates = collect_candidates(args, profile_url)
    if not args.fill_count:
        selected_candidates = selected_candidates[: args.count]
    for index, candidate in enumerate(selected_candidates, start=args.index):
        candidate["selected_index"] = index
        candidate["selection_strategy"] = "profile_order" if args.profile_order else "note_id_timestamp_desc"

    manifest = {
        "platform": "xiaohongshu",
        "started_at": started_at,
        "dry_run": args.dry_run,
        "out_root": str(creator_root.parent),
        "skill": {
            "name": "xiaohongshu-home-video-download",
            "script": str(Path(__file__).resolve()),
            "mode": "skip-download" if args.dry_run else "download",
            "link_skill": str(LINK_SCRIPT),
            "resource_skill": str(RESOURCE_SCRIPT),
        },
        "creators": [creator],
        "successes": [],
        "would_download": [],
        "skipped_existing": [],
        "failures": [],
    }

    success_or_plan_count = 0
    for candidate in selected_candidates:
        if success_or_plan_count >= args.count:
            break
        note_dir = creator_root / candidate["note_id"]
        try:
            if args.dry_run:
                snapshot_file, content_path, snapshot = write_note_artifacts(
                    note_dir,
                    profile_url,
                    candidate,
                    resource_manifest=None,
                    selection_candidates=selection_candidates,
                )
                entry = build_entry(
                    creator,
                    success_or_plan_count + 1,
                    candidate,
                    note_dir,
                    snapshot_file,
                    content_path,
                    snapshot,
                    dry_run=True,
                )
                manifest["would_download"].append(entry)
                success_or_plan_count += 1
                continue

            resource_result = run_resource_download(candidate, note_dir, creator_root, args)
            resource_manifest = resource_result.get("manifest") or {}
            snapshot_file, content_path, snapshot = write_note_artifacts(
                note_dir,
                profile_url,
                candidate,
                resource_manifest=resource_manifest,
                selection_candidates=selection_candidates,
            )
            status = resource_manifest.get("status")
            video_info = resource_manifest.get("video") or {}
            if resource_result["returncode"] != 0 or status != "success" or not video_info.get("looks_like_mp4"):
                manifest["failures"].append(
                    {
                        "creator": creator,
                        "index": candidate.get("selected_index"),
                        "note_id": candidate["note_id"],
                        "note_url": sanitize_url_for_manifest(candidate.get("note_url") or ""),
                        "error": f"resource_pack_status={status or 'missing'} returncode={resource_result['returncode']}",
                        "resource_pack_manifest": str(note_dir / "manifest.json") if (note_dir / "manifest.json").exists() else None,
                        "time": now_str(),
                    }
                )
                continue
            entry = build_entry(
                creator,
                success_or_plan_count + 1,
                candidate,
                note_dir,
                snapshot_file,
                content_path,
                snapshot,
                dry_run=False,
                resource_result=resource_result,
            )
            manifest["successes"].append(entry)
            success_or_plan_count += 1
        except Exception as exc:
            manifest["failures"].append(
                {
                    "creator": creator,
                    "index": candidate.get("selected_index"),
                    "note_id": candidate.get("note_id"),
                    "note_url": sanitize_url_for_manifest(candidate.get("note_url") or ""),
                    "error": redact_text(str(exc))[-3000:],
                    "time": now_str(),
                }
            )

    manifest["ended_at"] = now_str()
    manifest["summary"] = {
        "creators": 1,
        "downloaded": len(manifest["successes"]),
        "would_download": len(manifest["would_download"]),
        "skipped_existing": 0,
        "failed": len(manifest["failures"]),
        "dry_run": args.dry_run,
    }
    manifest_path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-xiaohongshu-latest-download.json"
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    manifest["manifest_path"] = str(manifest_path)
    write_json(manifest_path, manifest)

    if args.emit_single_summary:
        items = manifest["successes"] or manifest["would_download"]
        if not items:
            print(json.dumps({"manifest": str(manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
            return 1
        first = items[0]
        print(
            json.dumps(
                {
                    "note_id": first["note_id"],
                    "title": first.get("title") or "",
                    "note_dir": first["note_dir"],
                    "snapshot_file": first["snapshot_file"],
                    "media_files": first.get("media_files_count", 0),
                    "manifest": str(manifest_path),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(json.dumps({"manifest": str(manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
    return 0 if manifest["successes"] or manifest["would_download"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        print(f"[ERROR] {redact_text(exc)}", file=sys.stderr)
        raise SystemExit(2)
