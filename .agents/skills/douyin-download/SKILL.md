---
name: douyin-download
description: Download Douyin (抖音) videos using yt-dlp with browser-assisted URL extraction. Use when user provides a Douyin video URL (e.g., https://v.douyin.com/xxx or douyin.com/video/xxx). Supports video download, audio extraction (-x), format selection (-f), and all yt-dlp features.
---

# Douyin Video Download

## Workflow

yt-dlp's native Douyin extractor fails due to anti-bot detection on the API endpoint. Instead, this skill uses a hybrid approach:

1. **Browser (CDP)** opens the video page through the shared `web-access` CDP proxy at `http://127.0.0.1:3456` to get a pre-signed CDN URL
2. If `video.currentSrc` is a normal CDN URL, **yt-dlp** downloads using the CDN URL with proper headers
3. If `video.currentSrc` is a browser-only `blob:` URL, the script falls back to `performance.getEntriesByType("resource")`, finds the real `media-video` and `media-audio` CDN streams, downloads both, and merges them with **ffmpeg**

This enables full yt-dlp functionality: audio extraction, format selection, playlist support, etc. The browser-control step uses the existing shared `web-access` proxy by default, so repeated runs reuse the already authorized Chrome connection. It does not auto-start `scripts/douyin_cdp_bridge.mjs` in normal runs because a new direct Chrome debugging client can trigger Chrome's remote-debugging authorization prompt.

Note: the split-stream `blob:` fallback supports normal video downloads and audio-only extraction. Arbitrary yt-dlp format-selection flags are ignored in this fallback because Douyin has already exposed concrete video/audio stream URLs.

## Usage

### Basic video download
```bash
python scripts/dy_yt.py "https://v.douyin.com/Bcc5DDOY2cs/"
```

### CDP proxy and explicit direct fallback
```bash
python scripts/dy_yt.py "https://v.douyin.com/Bcc5DDOY2cs/"
```

The downloader defaults to `DOUYIN_CDP_PROXY_URL=http://127.0.0.1:3456`. If that shared proxy is unavailable or not connected to Chrome, the script fails with a clear CDP/proxy error instead of starting a new direct bridge.

For the project daily creator workflow, `download_douyin_latest.py` can also accept browser results produced outside the local CDP proxy:

```bash
python .\download_douyin_latest.py --from-feishu --videos-per-creator 1 --external-browser-manifest downloads\manifests\douyin-chrome-browser-results.json --transcribe --model large-v3-turbo --device cuda
```

Use this when a Codex Chrome plugin step has already opened the creator/video pages and written selected videos plus real CDN media URLs. See `references/external-browser-manifest.md` for the JSON contract. Matched videos will skip the internal CDP page parser; unmatched creators still fall back to the existing proxy path.

Only use the legacy direct bridge when the user intentionally accepts a one-off Chrome remote-debugging authorization prompt:

```bash
set DOUYIN_ALLOW_DIRECT_CDP=1
set DOUYIN_CDP_BRIDGE_URL=http://127.0.0.1:3457
python scripts/dy_yt.py "https://v.douyin.com/Bcc5DDOY2cs/"
```

### Audio only (MP3)
```bash
python scripts/dy_yt.py "https://v.douyin.com/Bcc5DDOY2cs/" "%(title)s.%(ext)s" -x --audio-format mp3
```

### Best quality
```bash
python scripts/dy_yt.py "https://v.douyin.com/Bcc5DDOY2cs/" "%(title)s.%(ext)s" -f best
```

### Custom output path
```bash
python scripts/dy_yt.py "https://v.douyin.com/Bcc5DDOY2cs/" "C:/Videos/douyin.%(ext)s"
```

## Arguments

| Arg | Description |
|-----|-------------|
| `douyin_url` | Douyin video URL (short link or full) |
| `output_template` | yt-dlp output template (default: `%(title)s.%(ext)s`) |
| `yt-dlp args...` | Any yt-dlp arguments (-x, -f, etc.) |

## Why this approach

yt-dlp's native extractor calls `https://www.douyin.com/aweme/v1/web/aweme/detail/` which:
- Returns empty (Content-Length: 0) when it detects non-browser requests
- Fails even with `--impersonate chrome` + fresh cookies

The browser first tries to extract the **pre-signed CDN URL** from `video.currentSrc` - this URL is already authenticated and bypasses the API anti-bot checks.

Some Douyin pages now play through Media Source Extensions and expose only a browser-local `blob:` URL in `video.currentSrc`. In that case, the script inspects browser resource timing entries and selects the real `media-video-*` and `media-audio-*` requests from `douyinvod.com`, then merges the streams locally.

## CDP Proxy Pattern (reference)

```bash
# 1. The Python script opens a tab through the shared proxy:
# GET http://127.0.0.1:3456/new?url=https://www.douyin.com/
#
# 2. It evaluates page JavaScript through the same proxy target:
# POST http://127.0.0.1:3456/eval?target=<targetId>
#
# 3. It downloads with yt-dlp, or downloads split streams and merges with ffmpeg:
yt-dlp --add-headers "Referer:https://www.douyin.com/" --add-headers "User-Agent:Mozilla/5.0..." "VIDEO_CDN_URL"
```

Avoid reverting to per-command `cdp-skill.js` calls or default direct `douyin_cdp_bridge.mjs` startup for this workflow. Those patterns open browser-level CDP connections outside the shared proxy and can repeatedly trigger Chrome remote-debugging authorization prompts.
