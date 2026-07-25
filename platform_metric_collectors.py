from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import cross_platform_model as model
import download_bili_following_latest as bili
import download_douyin_latest as douyin
import platform_schema as ps


ROOT = Path(__file__).resolve().parent
XHS_HOME_SCRIPT_DIR = ROOT / ".agents" / "skills" / "xhs-video-home" / "scripts"
XHS_DOWNLOADER_DIR = Path(r"E:\projects\codexProjects\test\XHS-Downloader")
XHS_DETAIL_HELPER = ROOT / "xhs_metric_detail.py"
XHS_STOP_RE = re.compile(
    r"security verification|request too frequent|requests too frequent|访问频繁|请求频繁|安全验证|验证码|验证",
    re.I,
)


class StopPlatformCollection(RuntimeError):
    """The platform signaled risk control; do not retry more items in this run."""


def redact_secrets(value: Any) -> str:
    text = re.sub(r"(xsec_token=)[^&\s]+", r"\1<redacted>", str(value or ""))
    text = re.sub(r"(cookie=)[^&\s]+", r"\1<redacted>", text, flags=re.I)
    return text


def plain_url(value: Any) -> str:
    text = model.cell_text(value).replace("&amp;", "&").strip()
    match = re.search(r"https?://[^\s)\]]+", text)
    return match.group(0).rstrip(").,，。") if match else text


def collect_bilibili(video: dict[str, Any]) -> dict[str, Any]:
    bvid = model.cell_text(video.get("平台视频ID"))
    if not bvid:
        match = re.search(r"\b(BV[0-9A-Za-z]+)\b", plain_url(video.get("视频链接")))
        bvid = match.group(1) if match else ""
    if not bvid:
        raise RuntimeError("Bilibili publication has no BVID")
    referer = f"https://www.bilibili.com/video/{bvid}/"
    query = urllib.parse.urlencode({"bvid": bvid})
    payload = bili.api_get_json(
        f"https://api.bilibili.com/x/web-interface/view?{query}",
        referer=referer,
    )
    if payload.get("code") != 0:
        raise RuntimeError(f"Bilibili view API failed: {payload.get('code')} {payload.get('message')}")
    stat = (payload.get("data") or {}).get("stat") or {}
    metrics = {
        "播放量": model.compact_number_to_int(stat.get("view")),
        "点赞量": model.compact_number_to_int(stat.get("like")),
        "投币数": model.compact_number_to_int(stat.get("coin")),
        "收藏数": model.compact_number_to_int(stat.get("favorite")),
        "分享数": model.compact_number_to_int(stat.get("share")),
        "评论数": model.compact_number_to_int(stat.get("reply")),
        "弹幕数": model.compact_number_to_int(stat.get("danmaku")),
    }
    if all(value is None for value in metrics.values()):
        raise RuntimeError(f"Bilibili view API returned no metrics for {bvid}")
    return {"platform_video_id": bvid, "source": "bilibili-view-api", "metrics": metrics}


def collect_douyin(video: dict[str, Any]) -> dict[str, Any]:
    aweme_id = model.cell_text(video.get("平台视频ID"))
    url = plain_url(video.get("视频链接"))
    if not url and aweme_id:
        url = f"https://www.douyin.com/video/{aweme_id}"
    if not url:
        raise RuntimeError("Douyin publication has no video URL or aweme ID")
    page = douyin.fetch_video_metadata(url)
    if page.get("blocked"):
        raise StopPlatformCollection("Douyin page reported login or risk-control verification")
    raw = page.get("metrics") or {}
    metrics = {
        "点赞量": model.compact_number_to_int(raw.get("likes")),
        "收藏数": model.compact_number_to_int(raw.get("collects")),
        "评论数": model.compact_number_to_int(raw.get("comments")),
        "分享数": model.compact_number_to_int(raw.get("shares")),
    }
    if all(value is None for value in metrics.values()):
        raise RuntimeError("Douyin detail DOM exposed no metric counters")
    return {"platform_video_id": aweme_id, "source": "douyin-detail-dom", "metrics": metrics}


def collect_youtube(video: dict[str, Any]) -> dict[str, Any]:
    video_id = model.cell_text(video.get("平台视频ID"))
    if not video_id:
        match = re.search(r"(?:youtu\.be/|youtube\.com/watch\?v=)([0-9A-Za-z_-]{11})", plain_url(video.get("视频链接")))
        video_id = match.group(1) if match else ""
    if not re.fullmatch(r"[0-9A-Za-z_-]{11}", video_id):
        raise RuntimeError("YouTube publication has no valid video ID")
    result = subprocess.run(
        [
            "yt-dlp",
            "--no-update",
            "--js-runtimes",
            "node",
            "--no-playlist",
            "--skip-download",
            "--dump-single-json",
            f"https://www.youtube.com/watch?v={video_id}",
        ],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "YouTube yt-dlp metadata failed: "
            + (result.stderr or result.stdout)[-2000:]
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"YouTube yt-dlp returned invalid JSON: {exc}") from exc
    metrics = {
        "播放量": model.compact_number_to_int(payload.get("view_count")),
        "点赞量": model.compact_number_to_int(payload.get("like_count")),
        "评论数": model.compact_number_to_int(payload.get("comment_count")),
        "粉丝数快照": model.compact_number_to_int(payload.get("channel_follower_count")),
    }
    if all(value is None for value in metrics.values()):
        raise RuntimeError(f"YouTube metadata returned no metrics for {video_id}")
    return {"platform_video_id": video_id, "source": "youtube-ytdlp", "metrics": metrics}


def _load_xhs_cdp_page():
    if not XHS_HOME_SCRIPT_DIR.joinpath("cdp_page.py").is_file():
        raise FileNotFoundError(f"Xiaohongshu CDP helper not found: {XHS_HOME_SCRIPT_DIR}")
    if str(XHS_HOME_SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(XHS_HOME_SCRIPT_DIR))
    from cdp_page import CdpPage, CdpTimeoutError

    return CdpPage, CdpTimeoutError


def _xhs_card_target(page, note_id: str) -> dict[str, Any] | None:
    return page.evaluate(
        """
        (noteId) => {
            const anchor = Array.from(document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]'))
                .find((item) => (item.href || item.getAttribute('href') || '').includes(noteId));
            if (!anchor) return null;
            const card = anchor.closest('.note-item, section, div') || anchor.parentElement || anchor;
            card.scrollIntoView({block: 'center', inline: 'center'});
            const rect = card.getBoundingClientRect();
            return {
                x: rect.left + rect.width / 2,
                y: rect.top + Math.min(rect.height / 2, 160),
                href: anchor.href || anchor.getAttribute('href') || ''
            };
        }
        """,
        note_id,
    )


def resolve_xhs_tokenized_url(profile_url: str, note_id: str) -> str:
    CdpPage, CdpTimeoutError = _load_xhs_cdp_page()
    with CdpPage.open(None) as page:
        page.set_default_timeout(30000)
        page.goto(profile_url, wait_until="domcontentloaded")
        try:
            page.wait_for_selector(
                "a[href*='/explore/'],a[href*='/discovery/item/']",
                state="attached",
                timeout=30000,
            )
        except CdpTimeoutError as exc:
            body = page.body_text(timeout_ms=1500)
            if XHS_STOP_RE.search(f"{page.url}\n{body}"):
                raise StopPlatformCollection("Xiaohongshu profile reported security verification") from exc
            raise RuntimeError("Xiaohongshu profile did not expose note cards") from exc
        page.wait_for_timeout(1500)
        target = _xhs_card_target(page, note_id)
        for _ in range(3):
            if target:
                break
            page.evaluate("window.scrollBy(0, Math.max(700, window.innerHeight * 0.8))")
            page.wait_for_timeout(1200)
            target = _xhs_card_target(page, note_id)
        if not target:
            raise RuntimeError(f"Xiaohongshu note {note_id} is not in the bounded recent profile cards")
        card_url = str(target.get("href") or "")
        if note_id in card_url and "xsec_token=" in card_url:
            return card_url
        page.wait_for_timeout(300)
        page.mouse.click(target["x"], target["y"])
        try:
            page.wait_for_url(re.compile(rf".*{re.escape(note_id)}.*"), timeout=15000)
        except CdpTimeoutError:
            page.wait_for_timeout(1000)
        body = page.body_text(timeout_ms=1500)
        if XHS_STOP_RE.search(f"{page.url}\n{body}"):
            raise StopPlatformCollection("Xiaohongshu note reported security verification")
        current_url = page.url
        if note_id in current_url and "xsec_token=" in current_url:
            return current_url
        if note_id in card_url and "xsec_token=" in card_url:
            return card_url
        raise StopPlatformCollection("Xiaohongshu profile card exposed no tokenized note URL")


def fetch_xhs_detail_metrics(tokenized_url: str, expected_note_id: str) -> dict[str, Any]:
    if not XHS_DETAIL_HELPER.is_file():
        raise FileNotFoundError(f"Xiaohongshu metric helper not found: {XHS_DETAIL_HELPER}")
    if not XHS_DOWNLOADER_DIR.joinpath("pyproject.toml").is_file():
        raise FileNotFoundError(f"XHS-Downloader project not found: {XHS_DOWNLOADER_DIR}")
    env = os.environ.copy()
    env["XHS_DOWNLOADER_DIR"] = str(XHS_DOWNLOADER_DIR)
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(XHS_DOWNLOADER_DIR),
            "python",
            str(XHS_DETAIL_HELPER),
        ],
        cwd=XHS_DOWNLOADER_DIR,
        env=env,
        input=tokenized_url + "\n",
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    if result.returncode != 0:
        detail = redact_secrets((result.stderr or result.stdout)[-2000:])
        if XHS_STOP_RE.search(detail):
            raise StopPlatformCollection(f"Xiaohongshu detail request hit risk control: {detail}")
        raise RuntimeError(f"Xiaohongshu detail request failed: {detail}")
    marker = "XHS_METRIC_RESULT="
    line = next((item for item in reversed(result.stdout.splitlines()) if item.startswith(marker)), None)
    if not line:
        raise RuntimeError("Xiaohongshu metric helper returned no structured result")
    payload = json.loads(line[len(marker) :])
    if str(payload.get("note_id") or "") != expected_note_id:
        raise RuntimeError(
            f"Xiaohongshu detail returned note {payload.get('note_id')}, expected {expected_note_id}"
        )
    metrics = payload.get("metrics") or {}
    if all(value is None for value in metrics.values()):
        raise RuntimeError(f"Xiaohongshu detail returned no metrics for {expected_note_id}")
    return metrics


def collect_xiaohongshu(video: dict[str, Any], creator: dict[str, Any] | None) -> dict[str, Any]:
    note_id = model.cell_text(video.get("平台视频ID"))
    if not note_id:
        match = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{16,32})", plain_url(video.get("视频链接")))
        note_id = match.group(1) if match else ""
    if not note_id:
        raise RuntimeError("Xiaohongshu publication has no note ID")
    profile_url = plain_url((creator or {}).get("主页链接"))
    if "/user/profile/" not in profile_url:
        user_id = model.cell_text((creator or {}).get("平台用户ID"))
        profile_url = f"https://www.xiaohongshu.com/user/profile/{user_id}" if user_id else ""
    if not profile_url:
        raise RuntimeError("Xiaohongshu publication has no linked creator profile")
    tokenized_url = resolve_xhs_tokenized_url(profile_url, note_id)
    try:
        metrics = fetch_xhs_detail_metrics(tokenized_url, note_id)
    finally:
        tokenized_url = ""
    return {"platform_video_id": note_id, "source": "xiaohongshu-detail-api", "metrics": metrics}


def collect(video: dict[str, Any], creator: dict[str, Any] | None = None) -> dict[str, Any]:
    platform = ps.video_platform(video)
    if platform == ps.PLATFORM_BILI:
        return collect_bilibili(video)
    if platform == ps.PLATFORM_DOUYIN:
        return collect_douyin(video)
    if platform == ps.PLATFORM_XIAOHONGSHU:
        return collect_xiaohongshu(video, creator)
    if platform == ps.PLATFORM_YOUTUBE:
        return collect_youtube(video)
    raise RuntimeError(f"Unsupported platform: {platform!r}")
