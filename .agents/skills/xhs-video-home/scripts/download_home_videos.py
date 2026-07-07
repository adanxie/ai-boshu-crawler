#!/usr/bin/env python3
"""Download the latest Xiaohongshu profile video notes."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
ROOT = SKILL_DIR.parents[2]
LINK_SCRIPT = SCRIPT_DIR / "get_xhs_video_links.py"
RESOURCE_SCRIPT = SCRIPT_DIR / "download_resource_pack.py"
DEFAULT_OUT_ROOT = ROOT / "downloads" / "xiaohongshu-home"
MANIFEST_ROOT = ROOT / "downloads" / "manifests"

NOTE_URL_RE = re.compile(r"(?:/explore/|/discovery/item/|/search_result/)([0-9a-fA-F]{16,32})")
USER_URL_RE = re.compile(r"xiaohongshu\.com/user/profile/([^/?#\s)\]]+)", re.I)
STOP_SIGNAL_RE = re.compile(
    r"security verification|request too frequent|requests too frequent|访问频繁|请求频繁|安全验证|验证",
    re.I,
)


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


def note_id_from_url(value: str) -> str:
    match = NOTE_URL_RE.search(str(value or ""))
    return match.group(1) if match else ""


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
        raise FileNotFoundError(f"link helper not found: {LINK_SCRIPT}")
    spec = importlib.util.spec_from_file_location("xhs_video_home_links", LINK_SCRIPT)
    if not spec or not spec.loader:
        raise RuntimeError(f"Could not load link helper: {LINK_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def browser_from_cdp(playwright, cdp_url: str | None):
    link_module = load_link_module()
    return playwright.chromium.connect_over_cdp(link_module.resolve_cdp_url(cdp_url))


def collect_profile_candidates(page, profile_url: str, profile_limit: int) -> list[dict[str, Any]]:
    last_error: Exception | None = None
    for attempt in range(2):
        page.goto(profile_url, wait_until="domcontentloaded")
        try:
            page.wait_for_selector("a[href*='/explore/'],a[href*='/discovery/item/']", state="attached", timeout=30000)
            break
        except PlaywrightTimeoutError as exc:
            last_error = exc
            try:
                body_text = page.locator("body").inner_text(timeout=1500)
            except Exception:
                body_text = ""
            if STOP_SIGNAL_RE.search(f"{page.url}\n{body_text}") or attempt == 1:
                raise RuntimeError(
                    "Xiaohongshu profile links did not appear before timeout. "
                    f"url={sanitize_url_for_manifest(page.url)}"
                ) from exc
            page.wait_for_timeout(1500)
    else:
        raise RuntimeError(f"Xiaohongshu profile links did not appear: {last_error}")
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


def order_candidates(
    candidates: list[dict[str, Any]],
    *,
    profile_order: bool,
    all_notes: bool,
) -> tuple[list[dict[str, Any]], str]:
    pool = list(candidates)
    strategy_prefix = "all_notes"
    if not all_notes and any(item.get("video_marker") for item in pool):
        pool = [item for item in pool if item.get("video_marker")]
        strategy_prefix = "video_marker"
    if profile_order:
        return pool, f"{strategy_prefix}_profile_order"
    return (
        sorted(pool, key=lambda item: (item.get("created_at_ms") or 0, -(item.get("profile_rank") or 0)), reverse=True),
        f"{strategy_prefix}_note_id_timestamp_desc",
    )


def collect_candidates(args: argparse.Namespace, profile_url: str) -> tuple[list[dict[str, Any]], str]:
    with sync_playwright() as playwright:
        browser = browser_from_cdp(playwright, args.cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            raw = collect_profile_candidates(page, profile_url, args.profile_limit)
            ordered, strategy = order_candidates(raw, profile_order=args.profile_order, all_notes=args.all_notes)
            return ordered, strategy
        finally:
            page.close()


def verify_candidate_url(profile_url: str, candidate: dict[str, Any], args: argparse.Namespace) -> tuple[str, str]:
    if args.no_verify_click:
        return candidate["note_url"], "dom"

    note_id = candidate["note_id"]
    with sync_playwright() as playwright:
        browser = browser_from_cdp(playwright, args.cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            page.goto(profile_url, wait_until="domcontentloaded")
            page.wait_for_selector("a[href*='/explore/'],a[href*='/discovery/item/']", state="attached", timeout=30000)
            rect = page.evaluate(
                """
                (noteId) => {
                    const anchor = Array.from(document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]'))
                        .find((item) => (item.href || item.getAttribute("href") || "").includes(noteId));
                    if (!anchor) return null;
                    const card = anchor.closest(".note-item, section, div") || anchor.parentElement || anchor;
                    card.scrollIntoView({ block: "center", inline: "center" });
                    const cardRect = card.getBoundingClientRect();
                    return {
                        x: cardRect.left + cardRect.width / 2,
                        y: cardRect.top + Math.min(cardRect.height / 2, 160),
                    };
                }
                """,
                note_id,
            )
            if not rect:
                return candidate["note_url"], "dom_fallback_no_card"
            page.wait_for_timeout(300)
            page.mouse.click(rect["x"], rect["y"])
            try:
                page.wait_for_url(re.compile(rf".*{re.escape(note_id)}.*"), timeout=15000)
            except PlaywrightTimeoutError:
                page.wait_for_timeout(1000)
            current_url = page.url
            if note_id in current_url:
                return current_url, "click"
            return candidate["note_url"], "dom_fallback_after_click"
        finally:
            page.close()


def list_media_files(note_dir: Path) -> list[dict[str, Any]]:
    suffixes = {
        ".mp4",
        ".m4v",
        ".mov",
        ".webm",
        ".mkv",
        ".m4a",
        ".mp3",
        ".wav",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".avif",
    }
    files: list[dict[str, Any]] = []
    if not note_dir.exists():
        return files
    for path in sorted(note_dir.rglob("*"), key=lambda item: (0 if item.parent == note_dir else 1, str(item))):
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


def first_xhs_detail_record(note_dir: Path) -> dict[str, Any]:
    detail_path = note_dir / "xhs_detail.json"
    if not detail_path.exists():
        return {}
    payload = read_json(detail_path)
    for record in payload.get("records") or []:
        if isinstance(record, dict) and record:
            return record
    return {}


def write_note_snapshot(
    note_dir: Path,
    candidate: dict[str, Any],
    selection_strategy: str,
    resource_manifest: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    note_dir.mkdir(parents=True, exist_ok=True)
    detail = first_xhs_detail_record(note_dir)
    video_copy = ((resource_manifest or {}).get("xhs_detail") or {}).get("video_copy") or {}
    title = str(video_copy.get("title") or detail.get("作品标题") or candidate.get("title") or "").strip()
    content = str(video_copy.get("description") or detail.get("作品描述") or candidate.get("raw_text") or "").strip()
    tags = video_copy.get("tags") or detail.get("作品标签") or []
    if isinstance(tags, str):
        tag_list = [part.strip() for part in re.split(r"[\s,，#]+", tags) if part.strip()]
    elif isinstance(tags, list):
        tag_list = [str(part).strip() for part in tags if str(part).strip()]
    else:
        tag_list = []
    media_files = list_media_files(note_dir)
    content_pieces = [part for part in [title, content, " ".join(tag_list)] if part]
    content_path = note_dir / "note-content.txt"
    write_text(content_path, "\n\n".join(content_pieces).strip() + ("\n" if content_pieces else ""))
    snapshot = {
        "source": "xhs-video-home",
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "note_id": candidate.get("note_id"),
        "note_url": sanitize_url_for_manifest(candidate.get("note_url") or ""),
        "selected_profile_rank": candidate.get("profile_rank"),
        "selection_strategy": selection_strategy,
        "link_verification": candidate.get("link_verification"),
        "inferred_created_at": candidate.get("inferred_created_at"),
        "title": title,
        "content": content,
        "tags": tag_list,
        "author": detail.get("作者昵称") or detail.get("作者") or "",
        "cover_url": candidate.get("cover_url") or "",
        "type": "video" if first_media_path(media_files, "video") else "unknown",
        "media_files": media_files,
        "resource_pack_manifest": str(note_dir / "manifest.json") if (note_dir / "manifest.json").exists() else None,
    }
    snapshot_file = note_dir / "note-snapshot.json"
    write_json(snapshot_file, snapshot)
    return snapshot_file, content_path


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
    result: dict[str, Any] = {
        "command": [redact_text(part) for part in command],
        "returncode": completed.returncode,
        "stdout_tail": redact_text(completed.stdout[-3000:]),
        "stderr_tail": redact_text(completed.stderr[-3000:]),
    }
    manifest_path = note_dir / "manifest.json"
    if manifest_path.exists():
        result["manifest"] = read_json(manifest_path)
    return result


def stop_signal(resource_result: dict[str, Any]) -> bool:
    manifest = resource_result.get("manifest") or {}
    text = "\n".join(
        [
            str(manifest.get("status") or ""),
            str(manifest.get("source_url") or ""),
            str(resource_result.get("stdout_tail") or ""),
            str(resource_result.get("stderr_tail") or ""),
            json.dumps(manifest.get("downloader") or {}, ensure_ascii=False),
        ]
    )
    return bool(STOP_SIGNAL_RE.search(text))


def creator_payload(profile_url: str, user_id: str, args: argparse.Namespace) -> dict[str, Any]:
    key = args.creator_key or compact_key(f"xhs_{user_id}")
    return {
        "key": key,
        "name": args.creator_name or "小红书博主",
        "url": sanitize_url_for_manifest(profile_url),
        "user_id": user_id,
        "source": "direct",
        "platform": "xiaohongshu",
    }


def candidate_public_payload(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "profile_rank": candidate.get("profile_rank"),
        "note_id": candidate.get("note_id"),
        "note_url": sanitize_url_for_manifest(candidate.get("note_url") or ""),
        "title": candidate.get("title") or "",
        "video_marker": bool(candidate.get("video_marker")),
        "is_pinned": bool(candidate.get("is_pinned")),
        "inferred_created_at": candidate.get("inferred_created_at"),
    }


def write_selection_file(note_dir: Path, candidate: dict[str, Any], strategy: str) -> Path:
    path = note_dir / "selection.json"
    write_json(
        path,
        {
            "selected_at": datetime.now().isoformat(timespec="seconds"),
            "selection_strategy": strategy,
            "candidate": candidate_public_payload(candidate),
            "link_verification": candidate.get("link_verification"),
        },
    )
    return path


def build_success_entry(
    creator: dict[str, Any],
    candidate: dict[str, Any],
    note_dir: Path,
    resource_result: dict[str, Any],
    selection_file: Path,
    snapshot_file: Path,
    content_path: Path,
) -> dict[str, Any]:
    resource_manifest = resource_result.get("manifest") or {}
    media_files = list_media_files(note_dir)
    return {
        "creator": creator,
        "note_id": candidate["note_id"],
        "title": candidate.get("title") or "",
        "note_url": sanitize_url_for_manifest(candidate.get("note_url") or ""),
        "note_dir": str(note_dir),
        "video_path": (resource_manifest.get("video") or {}).get("path") or first_media_path(media_files, "video"),
        "audio_path": (resource_manifest.get("audio") or {}).get("path") or first_media_path(media_files, "audio"),
        "metadata_path": resource_manifest.get("metadata_path") or str(note_dir / "metadata.json"),
        "xhs_detail_path": resource_manifest.get("xhs_detail_path") or str(note_dir / "xhs_detail.json"),
        "resource_pack_manifest": str(note_dir / "manifest.json"),
        "selection_file": str(selection_file),
        "snapshot_file": str(snapshot_file),
        "content_path": str(content_path),
        "media_files": [item.get("path") for item in media_files if item.get("path")],
        "media_files_count": len(media_files),
        "inferred_created_at": candidate.get("inferred_created_at"),
        "selection_strategy": candidate.get("selection_strategy"),
        "selected_profile_rank": candidate.get("profile_rank"),
        "link_verification": candidate.get("link_verification"),
        "resource_status": resource_manifest.get("status"),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download latest Xiaohongshu profile video notes.")
    parser.add_argument("profile", help="Xiaohongshu profile URL or user id")
    parser.add_argument("--count", type=int, default=1, help="Number of successful videos to output.")
    parser.add_argument("--index", type=int, default=1, help="Start from the nth selected latest candidate.")
    parser.add_argument("--profile-limit", "--limit", dest="profile_limit", type=int, default=20)
    parser.add_argument("--profile-order", action="store_true", help="Use raw profile order instead of note-id timestamp sorting.")
    parser.add_argument("--all-notes", action="store_true", help="Do not prefer visible video-marked cards.")
    parser.add_argument("--output-root", default=str(DEFAULT_OUT_ROOT), help="Root containing creator folders.")
    parser.add_argument("--creator-output-root", "--output", dest="creator_output_root", help="Exact creator folder for note directories.")
    parser.add_argument("--creator-key", help="Creator key folder under --output-root.")
    parser.add_argument("--creator-name", help="Creator name recorded in the manifest.")
    parser.add_argument("--manifest-output", help="Exact run manifest path.")
    parser.add_argument("--skip-download", "--dry-run", dest="dry_run", action="store_true", help="Write selection manifest only.")
    parser.add_argument("--cdp-url", help="Chrome DevTools HTTP or websocket URL.")
    parser.add_argument("--no-verify-click", action="store_true", help="Do not click profile cards to capture current note URLs.")
    parser.add_argument("--downloader-dir", type=Path, help="Path to JoeanAmier/XHS-Downloader.")
    parser.add_argument("--audio-format", choices=("m4a", "mp3", "wav"), default="m4a")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--xhs-timeout", type=int, default=10)
    parser.add_argument("--proxy", help="Optional proxy for XHS-Downloader. Do not use this for cookies.")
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
        raise FileNotFoundError(f"resource download script not found: {RESOURCE_SCRIPT}")

    user_id, profile_url = normalize_profile_url(args.profile)
    creator = creator_payload(profile_url, user_id, args)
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

    ordered_candidates, selection_strategy = collect_candidates(args, profile_url)
    for candidate in ordered_candidates:
        candidate["selection_strategy"] = selection_strategy
    attempt_pool = ordered_candidates[args.index - 1 :]

    manifest: dict[str, Any] = {
        "platform": "xiaohongshu",
        "skill": {
            "name": "xhs-video-home",
            "script": str(Path(__file__).resolve()),
            "mode": "skip-download" if args.dry_run else "download",
            "resource_script": str(RESOURCE_SCRIPT),
        },
        "started_at": now_str(),
        "profile_url": sanitize_url_for_manifest(profile_url),
        "user_id": user_id,
        "creator": creator,
        "selection_strategy": selection_strategy,
        "profile_candidates": [candidate_public_payload(item) for item in ordered_candidates[: args.profile_limit]],
        "successes": [],
        "would_download": [],
        "failures": [],
    }

    for candidate in attempt_pool:
        if len(manifest["successes"]) + len(manifest["would_download"]) >= args.count:
            break
        note_dir = creator_root / candidate["note_id"]
        try:
            download_url, verification = verify_candidate_url(profile_url, candidate, args)
            candidate["download_url"] = download_url
            candidate["note_url"] = sanitize_url_for_manifest(download_url)
            candidate["link_verification"] = verification
            selection_file = write_selection_file(note_dir, candidate, selection_strategy)

            if args.dry_run:
                snapshot_file, content_path = write_note_snapshot(note_dir, candidate, selection_strategy)
                manifest["would_download"].append(
                    {
                        **candidate_public_payload(candidate),
                        "creator": creator,
                        "note_dir": str(note_dir),
                        "selection_file": str(selection_file),
                        "snapshot_file": str(snapshot_file),
                        "content_path": str(content_path),
                        "selection_strategy": selection_strategy,
                        "link_verification": verification,
                    }
                )
                continue

            resource_result = run_resource_download(candidate, note_dir, creator_root, args)
            resource_manifest = resource_result.get("manifest") or {}
            snapshot_file, content_path = write_note_snapshot(note_dir, candidate, selection_strategy, resource_manifest)
            status = resource_manifest.get("status")
            video_info = resource_manifest.get("video") or {}
            if resource_result["returncode"] == 0 and status == "success" and video_info.get("looks_like_mp4"):
                manifest["successes"].append(
                    build_success_entry(
                        creator,
                        candidate,
                        note_dir,
                        resource_result,
                        selection_file,
                        snapshot_file,
                        content_path,
                    )
                )
                continue

            failure = {
                **candidate_public_payload(candidate),
                "creator": creator,
                "note_dir": str(note_dir),
                "selection_file": str(selection_file),
                "snapshot_file": str(snapshot_file),
                "content_path": str(content_path),
                "resource_pack_manifest": str(note_dir / "manifest.json") if (note_dir / "manifest.json").exists() else None,
                "error": f"resource_pack_status={status or 'missing'} returncode={resource_result['returncode']}",
                "time": now_str(),
            }
            if stop_signal(resource_result):
                failure["stop_signal"] = True
                manifest["failures"].append(failure)
                break
            manifest["failures"].append(failure)
        except Exception as exc:
            manifest["failures"].append(
                {
                    **candidate_public_payload(candidate),
                    "creator": creator,
                    "note_dir": str(note_dir),
                    "error": redact_text(str(exc))[-3000:],
                    "time": now_str(),
                }
            )
            if STOP_SIGNAL_RE.search(str(exc)):
                break

    manifest["ended_at"] = now_str()
    manifest["summary"] = {
        "requested": args.count,
        "downloaded": len(manifest["successes"]),
        "would_download": len(manifest["would_download"]),
        "failed": len(manifest["failures"]),
        "dry_run": args.dry_run,
        "selection_strategy": selection_strategy,
    }
    manifest_path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-xhs-video-home.json"
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    manifest["manifest_path"] = str(manifest_path)
    write_json(manifest_path, manifest)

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
