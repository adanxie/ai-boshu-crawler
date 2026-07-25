#!/usr/bin/env python3
"""Download the latest Xiaohongshu profile video notes."""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from cdp_page import CdpPage, CdpTimeoutError


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
ROOT = SKILL_DIR.parents[2]
RESOURCE_SCRIPT = SCRIPT_DIR / "download_resource_pack.py"
DEFAULT_OUT_ROOT = ROOT / "downloads" / "xiaohongshu-home"
MANIFEST_ROOT = ROOT / "downloads" / "manifests"

NOTE_URL_RE = re.compile(r"(?:/explore/|/discovery/item/|/search_result/)([0-9a-fA-F]{16,32})")
USER_URL_RE = re.compile(r"xiaohongshu\.com/user/profile/([^/?#\s)\]]+)", re.I)
STOP_SIGNAL_RE = re.compile(
    r"security verification|request too frequent|requests too frequent|访问频繁|请求频繁|安全验证|website-login/captcha",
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


class XhsSecurityStop(RuntimeError):
    pass


def sampled_ms(rng: random.Random, minimum: int, maximum: int, label: str) -> int:
    if minimum < 0 or maximum < minimum:
        raise ValueError(f"Invalid {label} range: {minimum}..{maximum}")
    return rng.randint(minimum, maximum)


def validate_timing_args(args: argparse.Namespace) -> None:
    ranges = [
        (args.profile_dwell_min_ms, args.profile_dwell_max_ms, "profile dwell"),
        (args.creator_cooldown_min_ms, args.creator_cooldown_max_ms, "creator cooldown"),
        (args.scroll_min_ms, args.scroll_max_ms, "scroll"),
        (args.click_move_min_ms, args.click_move_max_ms, "click move"),
        (args.click_hover_min_ms, args.click_hover_max_ms, "click hover"),
        (args.click_press_min_ms, args.click_press_max_ms, "click press"),
    ]
    for minimum, maximum, label in ranges:
        if minimum < 0 or maximum < minimum:
            raise RuntimeError(f"Invalid {label} range: {minimum}..{maximum}")
    if args.click_steps_min < 2 or args.click_steps_max < args.click_steps_min:
        raise RuntimeError(
            f"Invalid click steps range: {args.click_steps_min}..{args.click_steps_max}"
        )
    if args.signed_url_timeout_ms <= 0:
        raise RuntimeError("--signed-url-timeout-ms must be > 0")


def has_xsec_token(value: str) -> bool:
    try:
        query = parse_qsl(urlsplit(str(value or "")).query, keep_blank_values=True)
    except ValueError:
        return False
    return any(key.lower() == "xsec_token" and item.strip() for key, item in query)


def page_stop_reason(page) -> str:
    current_url = page.url
    try:
        body_text = page.body_text(timeout_ms=1500)
    except Exception:
        body_text = ""
    text = f"{current_url}\n{body_text}"
    match = STOP_SIGNAL_RE.search(text)
    return match.group(0) if match else ""


def assert_page_safe(page, phase: str) -> None:
    if reason := page_stop_reason(page):
        raise XhsSecurityStop(
            f"Xiaohongshu security stop during {phase}: signal={reason}; "
            f"url={sanitize_url_for_manifest(page.url)}"
        )


def collect_profile_candidates(
    page,
    profile_url: str,
    profile_limit: int,
    *,
    dwell_ms: int = 1800,
) -> list[dict[str, Any]]:
    page.goto(profile_url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector(
            "a[href*='/explore/'],a[href*='/discovery/item/']",
            state="attached",
            timeout=30000,
        )
    except CdpTimeoutError as exc:
        if reason := page_stop_reason(page):
            raise XhsSecurityStop(
                f"Xiaohongshu security stop while loading profile: signal={reason}; "
                f"url={sanitize_url_for_manifest(page.url)}"
            ) from exc
        raise RuntimeError(
            "Xiaohongshu profile links did not appear before timeout. "
            f"url={sanitize_url_for_manifest(page.url)}"
        ) from exc
    assert_page_safe(page, "profile discovery")
    if dwell_ms:
        page.wait_for_timeout(dwell_ms)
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
    with CdpPage.open(args.cdp_url) as page:
        page.set_default_timeout(30000)
        raw = collect_profile_candidates(page, profile_url, args.profile_limit)
        ordered, strategy = order_candidates(raw, profile_order=args.profile_order, all_notes=args.all_notes)
        return ordered, strategy


def collect_candidates_on_page(
    page,
    args: argparse.Namespace,
    profile_url: str,
    *,
    dwell_ms: int,
) -> tuple[list[dict[str, Any]], str]:
    raw = collect_profile_candidates(page, profile_url, args.profile_limit, dwell_ms=dwell_ms)
    return order_candidates(raw, profile_order=args.profile_order, all_notes=args.all_notes)


def signed_candidate_urls(page, note_id: str, target_ids_before: set[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    current_url = page.url
    if note_id in current_url:
        found.append((current_url, "click_current"))
    anchor_urls = page.evaluate(
        """
        (noteId) => Array.from(document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]'))
            .map((item) => item.href || item.getAttribute("href") || "")
            .filter((href) => href.includes(noteId))
        """,
        note_id,
    )
    found.extend((str(url), "click_dom") for url in anchor_urls or [] if url)
    for target in page.target_infos():
        target_id = str(target.get("targetId") or "")
        target_url = str(target.get("url") or "")
        if target_id not in target_ids_before and note_id in target_url:
            found.append((target_url, "click_new_target"))
    return found


def capture_signed_candidate_url(
    page,
    candidate: dict[str, Any],
    args: argparse.Namespace,
    rng: random.Random,
) -> tuple[str, str, dict[str, int]]:
    note_url = str(candidate.get("note_url") or "")
    if has_xsec_token(note_url):
        return note_url, "dom", {"clicked": 0}
    if args.no_verify_click:
        raise RuntimeError(f"Selected note {candidate['note_id']} has no xsec_token in its DOM URL")

    note_id = candidate["note_id"]
    assert_page_safe(page, "before signed URL click")
    page.activate()
    target_ids_before = {str(item.get("targetId") or "") for item in page.target_infos()}
    page.evaluate(
        """
        (noteId) => {
            const anchor = Array.from(document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]'))
                .find((item) => (item.href || item.getAttribute("href") || "").includes(noteId));
            const card = anchor?.closest(".note-item, section, div") || anchor?.parentElement || anchor;
            if (!card) return false;
            card.scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
            return true;
        }
        """,
        note_id,
    )
    scroll_ms = sampled_ms(rng, args.scroll_min_ms, args.scroll_max_ms, "scroll")
    if scroll_ms:
        page.wait_for_timeout(scroll_ms)
    rect = page.evaluate(
        """
        (noteId) => {
            const anchor = Array.from(document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]'))
                .find((item) => (item.href || item.getAttribute("href") || "").includes(noteId));
            const card = anchor?.closest(".note-item, section, div") || anchor?.parentElement || anchor;
            if (!card) return null;
            const box = card.getBoundingClientRect();
            return {
                x: box.left + box.width / 2,
                y: box.top + Math.min(box.height / 2, 160),
                width: window.innerWidth,
                height: window.innerHeight,
            };
        }
        """,
        note_id,
    )
    if not rect:
        raise RuntimeError(f"Selected note card disappeared before click: {note_id}")

    move_ms = sampled_ms(rng, args.click_move_min_ms, args.click_move_max_ms, "click move")
    hover_ms = sampled_ms(rng, args.click_hover_min_ms, args.click_hover_max_ms, "click hover")
    press_ms = sampled_ms(rng, args.click_press_min_ms, args.click_press_max_ms, "click press")
    steps = rng.randint(args.click_steps_min, args.click_steps_max)
    start_x = rng.uniform(max(1.0, rect["width"] * 0.15), max(2.0, rect["width"] * 0.85))
    start_y = rng.uniform(max(1.0, rect["height"] * 0.15), max(2.0, rect["height"] * 0.85))
    control_x = (start_x + rect["x"]) / 2 + rng.uniform(-80.0, 80.0)
    control_y = (start_y + rect["y"]) / 2 + rng.uniform(-60.0, 60.0)
    page.mouse.human_click(
        rect["x"],
        rect["y"],
        start_x=start_x,
        start_y=start_y,
        control_x=control_x,
        control_y=control_y,
        duration_ms=move_ms,
        steps=steps,
        hover_ms=hover_ms,
        press_ms=press_ms,
    )

    deadline = time.monotonic() + args.signed_url_timeout_ms / 1000
    new_target_ids: set[str] = set()
    try:
        while time.monotonic() < deadline:
            target_infos = page.target_infos()
            current_target_ids = {str(item.get("targetId") or "") for item in target_infos}
            new_target_ids.update(current_target_ids - target_ids_before)
            for target in target_infos:
                target_id = str(target.get("targetId") or "")
                if target_id in target_ids_before:
                    continue
                target_url = str(target.get("url") or "")
                target_title = str(target.get("title") or "")
                if reason := STOP_SIGNAL_RE.search(f"{target_url}\n{target_title}"):
                    raise XhsSecurityStop(
                        "Xiaohongshu security stop in click-created target: "
                        f"signal={reason.group(0)}; url={sanitize_url_for_manifest(target_url)}"
                    )
            for signed_url, source in signed_candidate_urls(page, note_id, target_ids_before):
                if has_xsec_token(signed_url):
                    return signed_url, source, {
                        "clicked": 1,
                        "scroll_ms": scroll_ms,
                        "move_ms": move_ms,
                        "hover_ms": hover_ms,
                        "press_ms": press_ms,
                        "steps": steps,
                    }
            if STOP_SIGNAL_RE.search(page.url):
                assert_page_safe(page, "signed URL capture")
            page.wait_for_timeout(250)
        assert_page_safe(page, "signed URL capture timeout")
        raise RuntimeError(f"Selected note URL did not expose a non-empty xsec_token: {note_id}")
    finally:
        for target_id in new_target_ids:
            try:
                page.close_target(target_id)
            except Exception as exc:
                print(f"[WARN] Could not close click-created target {target_id}: {exc}", file=sys.stderr)


def verify_candidate_url(profile_url: str, candidate: dict[str, Any], args: argparse.Namespace) -> tuple[str, str]:
    if has_xsec_token(str(candidate.get("note_url") or "")):
        return str(candidate["note_url"]), "dom"
    if args.no_verify_click:
        raise RuntimeError(f"Selected note {candidate['note_id']} has no xsec_token in its DOM URL")

    rng = random.Random(args.random_seed)
    with CdpPage.open(args.cdp_url, background=False) as page:
        page.set_default_timeout(30000)
        page.activate()
        dwell_ms = sampled_ms(
            rng,
            args.profile_dwell_min_ms,
            args.profile_dwell_max_ms,
            "profile dwell",
        )
        collect_profile_candidates(page, profile_url, args.profile_limit, dwell_ms=dwell_ms)
        signed_url, source, _ = capture_signed_candidate_url(page, candidate, args, rng)
        return signed_url, source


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


def batch_base_entry(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "creator": item.get("creator") or {},
        "index": item.get("index") or 1,
        "note_id": item.get("note_id"),
        "title": item.get("title") or "",
        "note_url": sanitize_url_for_manifest(item.get("signed_url") or item.get("note_url") or ""),
        "note_dir": item.get("note_dir"),
        "selection_file": item.get("selection_file"),
        "snapshot_file": item.get("snapshot_file"),
        "content_path": item.get("content_path"),
        "inferred_created_at": item.get("inferred_created_at"),
        "selection_strategy": item.get("selection_strategy"),
        "selected_profile_rank": item.get("selected_profile_rank"),
        "link_verification": item.get("capture_source"),
        "captured_at": item.get("captured_at"),
    }


def candidate_from_discovery(item: dict[str, Any]) -> dict[str, Any]:
    signed_url = str(item.get("signed_url") or "")
    return {
        "profile_rank": item.get("selected_profile_rank"),
        "note_id": item.get("note_id"),
        "note_url": signed_url,
        "download_url": signed_url,
        "title": item.get("title") or "",
        "raw_text": item.get("raw_text") or "",
        "cover_url": item.get("cover_url") or "",
        "video_marker": True,
        "is_pinned": bool(item.get("is_pinned")),
        "inferred_created_at": item.get("inferred_created_at"),
        "created_at_ms": item.get("created_at_ms") or 0,
        "selection_strategy": item.get("selection_strategy"),
        "link_verification": item.get("capture_source"),
    }


def discovery_status(manifest: dict[str, Any]) -> str:
    pending = len(manifest.get("pending_downloads") or [])
    failures = len(manifest.get("failures") or [])
    if manifest.get("security_stop"):
        return "partial_security_stop" if pending else "failed"
    if not manifest.get("ended_at"):
        return "discovering"
    if failures:
        return "partial" if pending else "failed"
    return "complete"


def update_discovery_manifest(manifest: dict[str, Any], path: Path) -> None:
    manifest["status"] = discovery_status(manifest)
    manifest["updated_at"] = now_str()
    manifest["summary"] = {
        "creators_total": len(manifest.get("creators") or []),
        "creators_attempted": len(manifest.get("interaction_log") or []),
        "pending_downloads": len(manifest.get("pending_downloads") or []),
        "skipped_existing": len(manifest.get("skipped_existing") or []),
        "failed_extraction": len(manifest.get("failures") or []),
        "not_attempted_after_stop": len(manifest.get("not_attempted_after_stop") or []),
    }
    write_json(path, manifest)


def batch_discovery_item(
    creator: dict[str, Any],
    candidate: dict[str, Any],
    *,
    index: int,
    note_dir: Path,
    selection_file: Path,
    snapshot_file: Path,
    content_path: Path,
    signed_url: str,
    capture_source: str,
    interaction: dict[str, Any],
) -> dict[str, Any]:
    return {
        "creator": creator,
        "index": index,
        "note_id": candidate.get("note_id"),
        "title": candidate.get("title") or "",
        "note_url": sanitize_url_for_manifest(signed_url),
        "signed_url": signed_url,
        "captured_at": now_str(),
        "capture_source": capture_source,
        "note_dir": str(note_dir),
        "selection_file": str(selection_file),
        "snapshot_file": str(snapshot_file),
        "content_path": str(content_path),
        "raw_text": candidate.get("raw_text") or "",
        "cover_url": candidate.get("cover_url") or "",
        "is_pinned": bool(candidate.get("is_pinned")),
        "inferred_created_at": candidate.get("inferred_created_at"),
        "created_at_ms": candidate.get("created_at_ms") or 0,
        "selection_strategy": candidate.get("selection_strategy"),
        "selected_profile_rank": candidate.get("profile_rank"),
        "interaction": interaction,
    }


def discover_batch_urls(
    batch: dict[str, Any],
    args: argparse.Namespace,
    discovery_path: Path,
) -> dict[str, Any]:
    creators = [item for item in batch.get("creators") or [] if isinstance(item, dict)]
    existing_note_ids = {str(item) for item in batch.get("existing_note_ids") or [] if str(item)}
    videos_per_creator = int(batch.get("videos_per_creator") or 1)
    if videos_per_creator != 1:
        raise RuntimeError("Batch Xiaohongshu discovery currently requires videos_per_creator=1")
    max_total = batch.get("max_total_videos")
    max_total = int(max_total) if max_total is not None else None
    rng = random.Random(args.random_seed)
    output_root = Path(args.output_root)
    if not output_root.is_absolute():
        output_root = ROOT / output_root
    output_root.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "platform": "xiaohongshu",
        "phase": "url_discovery",
        "started_at": now_str(),
        "creators": creators,
        "pending_downloads": [],
        "skipped_existing": [],
        "failures": [],
        "not_attempted_after_stop": [],
        "interaction_log": [],
        "security_stop": None,
    }
    update_discovery_manifest(manifest, discovery_path)

    if not creators:
        manifest["ended_at"] = now_str()
        update_discovery_manifest(manifest, discovery_path)
        return manifest

    try:
        with CdpPage.open(args.cdp_url, background=False) as page:
            page.set_default_timeout(30000)
            page.activate()
            for creator_index, creator in enumerate(creators):
                if max_total is not None and len(manifest["pending_downloads"]) >= max_total:
                    manifest["not_attempted_after_stop"].extend(
                        {
                            "creator": item,
                            "reason": "max_total_videos_reached",
                        }
                        for item in creators[creator_index:]
                    )
                    break

                interaction: dict[str, Any] = {
                    "creator_key": creator.get("key"),
                    "profile_navigations": 1,
                    "card_clicks": 0,
                }
                dwell_ms = sampled_ms(
                    rng,
                    args.profile_dwell_min_ms,
                    args.profile_dwell_max_ms,
                    "profile dwell",
                )
                interaction["profile_dwell_ms"] = dwell_ms
                manifest["interaction_log"].append(interaction)
                try:
                    _, profile_url = normalize_profile_url(str(creator.get("url") or creator.get("user_id") or ""))
                    page.activate()
                    ordered, selection_strategy = collect_candidates_on_page(
                        page,
                        args,
                        profile_url,
                        dwell_ms=dwell_ms,
                    )
                    if not ordered:
                        raise RuntimeError("Xiaohongshu profile exposed no selectable video candidate")
                    candidate = ordered[0]
                    candidate["selection_strategy"] = selection_strategy
                    creator_root = output_root / str(creator.get("key") or compact_key(f"xhs_{creator_index + 1}"))
                    note_dir = creator_root / str(candidate["note_id"])

                    if candidate["note_id"] in existing_note_ids:
                        candidate["link_verification"] = "dom_existing"
                        selection_file = write_selection_file(note_dir, candidate, selection_strategy)
                        snapshot_file, content_path = write_note_snapshot(note_dir, candidate, selection_strategy)
                        skipped = {
                            **batch_base_entry(
                                {
                                    "creator": creator,
                                    "index": 1,
                                    "note_id": candidate["note_id"],
                                    "title": candidate.get("title") or "",
                                    "note_url": candidate.get("note_url") or "",
                                    "note_dir": str(note_dir),
                                    "selection_file": str(selection_file),
                                    "snapshot_file": str(snapshot_file),
                                    "content_path": str(content_path),
                                    "inferred_created_at": candidate.get("inferred_created_at"),
                                    "selection_strategy": selection_strategy,
                                    "selected_profile_rank": candidate.get("profile_rank"),
                                    "capture_source": "dom_existing",
                                }
                            ),
                            "reason": "already_in_feishu",
                            "skipped_existing": True,
                        }
                        manifest["skipped_existing"].append(skipped)
                    else:
                        signed_url, capture_source, click_timing = capture_signed_candidate_url(
                            page,
                            candidate,
                            args,
                            rng,
                        )
                        if not has_xsec_token(signed_url):
                            raise RuntimeError(
                                f"Selected note URL has no non-empty xsec_token: {candidate['note_id']}"
                            )
                        interaction["card_clicks"] = int(click_timing.get("clicked") or 0)
                        interaction["click_timing"] = click_timing
                        candidate["note_url"] = signed_url
                        candidate["download_url"] = signed_url
                        candidate["link_verification"] = capture_source
                        selection_file = write_selection_file(note_dir, candidate, selection_strategy)
                        snapshot_file, content_path = write_note_snapshot(note_dir, candidate, selection_strategy)
                        manifest["pending_downloads"].append(
                            batch_discovery_item(
                                creator,
                                candidate,
                                index=1,
                                note_dir=note_dir,
                                selection_file=selection_file,
                                snapshot_file=snapshot_file,
                                content_path=content_path,
                                signed_url=signed_url,
                                capture_source=capture_source,
                                interaction=interaction,
                            )
                        )
                except XhsSecurityStop as exc:
                    failure = {
                        "creator": creator,
                        "index": 1,
                        "kind": "security_stop",
                        "error": redact_text(str(exc))[-3000:],
                        "time": now_str(),
                    }
                    manifest["failures"].append(failure)
                    manifest["security_stop"] = failure
                    manifest["not_attempted_after_stop"].extend(
                        {
                            "creator": item,
                            "reason": "security_stop",
                        }
                        for item in creators[creator_index + 1 :]
                    )
                    update_discovery_manifest(manifest, discovery_path)
                    break
                except Exception as exc:
                    manifest["failures"].append(
                        {
                            "creator": creator,
                            "index": 1,
                            "kind": "extraction_error",
                            "error": redact_text(str(exc))[-3000:],
                            "time": now_str(),
                        }
                    )
                finally:
                    update_discovery_manifest(manifest, discovery_path)

                if creator_index < len(creators) - 1:
                    cooldown_ms = sampled_ms(
                        rng,
                        args.creator_cooldown_min_ms,
                        args.creator_cooldown_max_ms,
                        "creator cooldown",
                    )
                    interaction["creator_cooldown_ms"] = cooldown_ms
                    update_discovery_manifest(manifest, discovery_path)
                    if cooldown_ms:
                        page.wait_for_timeout(cooldown_ms)
    except Exception as exc:
        if not manifest["security_stop"]:
            manifest["failures"].append(
                {
                    "creator": {},
                    "index": None,
                    "kind": "browser_session_error",
                    "error": redact_text(str(exc))[-3000:],
                    "time": now_str(),
                }
            )

    manifest["ended_at"] = now_str()
    update_discovery_manifest(manifest, discovery_path)
    return manifest


def run_batch_downloads(
    discovery_path: Path,
    args: argparse.Namespace,
    run_manifest_path: Path,
) -> dict[str, Any]:
    discovery = read_json(discovery_path)
    pending = [item for item in discovery.get("pending_downloads") or [] if isinstance(item, dict)]
    manifest: dict[str, Any] = {
        "platform": "xiaohongshu",
        "skill": {
            "name": "xhs-video-home",
            "script": str(Path(__file__).resolve()),
            "mode": "batch-discover-then-download",
            "browser_driver": "single-visible-target-raw-cdp",
        },
        "started_at": discovery.get("started_at") or now_str(),
        "discovery_manifest": str(discovery_path),
        "discovery_status": discovery.get("status"),
        "successes": [],
        "would_download": [],
        "skipped_existing": discovery.get("skipped_existing") or [],
        "failures": discovery.get("failures") or [],
        "not_attempted_after_stop": discovery.get("not_attempted_after_stop") or [],
    }
    write_json(run_manifest_path, manifest)

    for item in pending:
        base = batch_base_entry(item)
        creator = item.get("creator") or {}
        note_dir = Path(str(item.get("note_dir") or ""))
        candidate = candidate_from_discovery(item)
        captured_at = datetime.strptime(str(item["captured_at"]), "%Y-%m-%d %H:%M:%S")
        token_age_seconds = max(0.0, (datetime.now() - captured_at).total_seconds())
        if args.dry_run:
            manifest["would_download"].append(
                {
                    **base,
                    "dry_run": True,
                    "metadata_only": bool(creator.get("metadata_only")),
                    "token_age_seconds": round(token_age_seconds, 3),
                }
            )
            write_json(run_manifest_path, manifest)
            continue
        if creator.get("metadata_only"):
            snapshot_file, content_path = write_note_snapshot(
                note_dir,
                candidate,
                str(item.get("selection_strategy") or ""),
            )
            manifest["successes"].append(
                {
                    **base,
                    "dry_run": False,
                    "metadata_only": True,
                    "resource_status": "metadata_only",
                    "video_path": None,
                    "media_files": [],
                    "media_files_count": 0,
                    "snapshot_file": str(snapshot_file),
                    "content_path": str(content_path),
                    "token_age_seconds": round(token_age_seconds, 3),
                }
            )
            write_json(run_manifest_path, manifest)
            continue

        try:
            creator_root = note_dir.parent
            resource_result = run_resource_download(candidate, note_dir, creator_root, args)
            resource_manifest = resource_result.get("manifest") or {}
            snapshot_file, content_path = write_note_snapshot(
                note_dir,
                candidate,
                str(item.get("selection_strategy") or ""),
                resource_manifest,
            )
            status = resource_manifest.get("status")
            video_info = resource_manifest.get("video") or {}
            if resource_result["returncode"] != 0 or status != "success" or not video_info.get("looks_like_mp4"):
                raise RuntimeError(
                    f"resource_pack_status={status or 'missing'} returncode={resource_result['returncode']}"
                )
            success = build_success_entry(
                creator,
                candidate,
                note_dir,
                resource_result,
                Path(str(item["selection_file"])),
                snapshot_file,
                content_path,
            )
            success.update(
                {
                    "index": item.get("index") or 1,
                    "metadata_only": False,
                    "token_age_seconds": round(token_age_seconds, 3),
                }
            )
            manifest["successes"].append(success)
        except Exception as exc:
            manifest["failures"].append(
                {
                    **base,
                    "kind": "download_error",
                    "error": redact_text(str(exc))[-3000:],
                    "time": now_str(),
                    "token_age_seconds": round(token_age_seconds, 3),
                }
            )
        write_json(run_manifest_path, manifest)

    manifest["ended_at"] = now_str()
    metadata_only = sum(1 for item in manifest["successes"] if item.get("metadata_only"))
    extraction_failures = sum(1 for item in manifest["failures"] if item.get("kind") != "download_error")
    download_failures = sum(1 for item in manifest["failures"] if item.get("kind") == "download_error")
    manifest["summary"] = {
        "creators": len(discovery.get("creators") or []),
        "pending_downloads": len(pending),
        "downloaded": len(manifest["successes"]),
        "media_downloaded": len(manifest["successes"]) - metadata_only,
        "metadata_only": metadata_only,
        "would_download": len(manifest["would_download"]),
        "skipped_existing": len(manifest["skipped_existing"]),
        "failed": len(manifest["failures"]),
        "failed_extraction": extraction_failures,
        "failed_download": download_failures,
        "not_attempted_after_stop": len(manifest["not_attempted_after_stop"]),
        "discovery_status": discovery.get("status"),
        "dry_run": args.dry_run,
    }
    manifest["manifest_path"] = str(run_manifest_path)
    write_json(run_manifest_path, manifest)
    return manifest


def run_batch_mode(args: argparse.Namespace) -> int:
    batch_path = Path(args.batch_input)
    if not batch_path.is_absolute():
        batch_path = ROOT / batch_path
    batch = read_json(batch_path)
    discovery_path = Path(args.discovery_manifest_output)
    if not discovery_path.is_absolute():
        discovery_path = ROOT / discovery_path
    run_manifest_path = Path(args.manifest_output)
    if not run_manifest_path.is_absolute():
        run_manifest_path = ROOT / run_manifest_path

    discover_batch_urls(batch, args, discovery_path)
    manifest = run_batch_downloads(discovery_path, args, run_manifest_path)
    print(json.dumps({"manifest": str(run_manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
    return 1 if manifest["failures"] else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download latest Xiaohongshu profile video notes.")
    parser.add_argument("profile", nargs="?", help="Xiaohongshu profile URL or user id")
    parser.add_argument("--batch-input", help="JSON request containing creators and existing note ids.")
    parser.add_argument(
        "--discovery-manifest-output",
        help="Manifest containing all discovered signed URLs before downloads start.",
    )
    parser.add_argument("--count", type=int, default=1, help="Number of successful videos to output.")
    parser.add_argument("--index", type=int, default=1, help="Start from the nth selected latest candidate.")
    parser.add_argument("--profile-limit", "--limit", dest="profile_limit", type=int, default=3)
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
    parser.add_argument("--profile-dwell-min-ms", type=int, default=3000)
    parser.add_argument("--profile-dwell-max-ms", type=int, default=7000)
    parser.add_argument("--creator-cooldown-min-ms", type=int, default=15000)
    parser.add_argument("--creator-cooldown-max-ms", type=int, default=30000)
    parser.add_argument("--scroll-min-ms", type=int, default=600)
    parser.add_argument("--scroll-max-ms", type=int, default=1200)
    parser.add_argument("--click-move-min-ms", type=int, default=500)
    parser.add_argument("--click-move-max-ms", type=int, default=1200)
    parser.add_argument("--click-hover-min-ms", type=int, default=400)
    parser.add_argument("--click-hover-max-ms", type=int, default=1200)
    parser.add_argument("--click-press-min-ms", type=int, default=80)
    parser.add_argument("--click-press-max-ms", type=int, default=180)
    parser.add_argument("--click-steps-min", type=int, default=12)
    parser.add_argument("--click-steps-max", type=int, default=30)
    parser.add_argument("--signed-url-timeout-ms", type=int, default=10000)
    parser.add_argument("--random-seed", type=int)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    validate_timing_args(args)
    if args.batch_input:
        if args.profile:
            raise RuntimeError("profile positional argument cannot be combined with --batch-input")
        if not args.discovery_manifest_output:
            raise RuntimeError("--batch-input requires --discovery-manifest-output")
        if not args.manifest_output:
            raise RuntimeError("--batch-input requires --manifest-output")
        return run_batch_mode(args)
    if not args.profile:
        raise RuntimeError("profile is required unless --batch-input is used")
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
            "browser_driver": "target-scoped-raw-cdp",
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
