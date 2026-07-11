---
name: xhs-video-home
description: 下载小红书主页最新 1 条或多条视频
---

# Xiaohongshu Home Video Download

Use this skill when the input is a Xiaohongshu creator homepage and the expected result is the latest video note resource pack(s) for that creator.

The skill is self-contained under `xhs-video-home/scripts`:

1. `download_home_videos.py` opens the profile in the user's logged-in Chrome/CDP session, selects latest video candidates, and writes a run manifest.
2. `download_resource_pack.py` downloads each selected note URL into `video.mp4`, audio, metadata, hashes, and `xhs_detail.json`.
3. `get_xhs_video_links.py` remains available as a low-level link extraction/debug helper.

## Preconditions

- Chrome must already be running with the user's Xiaohongshu login state and DevTools on port `9222`.
- The Python environment must provide `websocket-client`; the skill uses a target-scoped raw CDP connection.
- The skill creates and closes its own background tab. It does not initialize, reuse, or close pre-existing user tabs.
- Do not print, export, or persist cookies.
- Current signed note URLs are used only for download. Persisted manifests remove `xsec_token`.
- If Xiaohongshu shows security verification, request-too-frequent, or repeated no-MP4 results, stop and report the manifest path. Do not retry-loop.

## Quick Start

From the `AI博主爬取` project root:

```powershell
python .agents\skills\xhs-video-home\scripts\download_home_videos.py "https://www.xiaohongshu.com/user/profile/USER_ID" --count 1
```

Download more latest videos:

```powershell
python .agents\skills\xhs-video-home\scripts\download_home_videos.py "PROFILE_URL" --count 3
```

Dry-run selection without downloading media:

```powershell
python .agents\skills\xhs-video-home\scripts\download_home_videos.py "PROFILE_URL" --count 3 --skip-download
```

Use a specific Chrome DevTools endpoint:

```powershell
python .agents\skills\xhs-video-home\scripts\download_home_videos.py "PROFILE_URL" --cdp-url "http://[::1]:9222"
```

## Selection Rules

- Default selection is `video_marker_note_id_timestamp_desc` when the profile exposes video markers.
- If no reliable video markers are visible, the fallback is `note_id_timestamp_desc`.
- The note timestamp is inferred from the first 8 hex characters of the note id. This avoids treating pinned older works as latest.
- `--profile-order` uses raw visible profile order and should only be used when explicitly requested.
- The runner inspects the first three profile cards by default. This covers a pinned older note plus up to two same-day posts without scanning deep into the profile.
- The runner is bounded by `--profile-limit` and tries later candidates only until `--count` successful video downloads are produced.

## Common Options

- `--count N`: number of videos to output; default is `1`.
- `--index N`: start from the Nth selected latest candidate; default is `1`.
- `--profile-limit N`: number of profile cards to inspect; default is `3`.
- `--profile-order`: use raw profile order instead of timestamp sorting.
- `--skip-download`: write selection manifest only.
- `--no-verify-click`: use DOM note URLs without clicking cards to refresh signed parameters.
- `--downloader-dir <path>`: override the local `JoeanAmier/XHS-Downloader` checkout.
- `--output-root <path>`: output root; default is `downloads/xiaohongshu-home`.
- `--manifest-output <path>`: exact run manifest path.

## Outputs

The default output layout is:

```text
downloads/xiaohongshu-home/<creator_key>/<note_id>/
```

Each successful note folder contains:

- `video.mp4`
- `audio.m4a`, `audio.mp3`, or `audio.wav` when the video has audio
- `metadata.json`
- `ffprobe.json`
- `xhs_detail.json`
- `manifest.json`
- `hashes.sha256`
- `selection.json`
- `source_download/`

The run manifest is written under:

```text
downloads/manifests/*-xhs-video-home.json
```

Treat a run as successful only when the run manifest summary reports the requested successful download count and each resource `manifest.json` has `"status": "success"` plus `"video": {"looks_like_mp4": true, ...}`.

## Link-Only Debug Helper

Use this only when you need to inspect profile link extraction without downloading:

```powershell
python .agents\skills\xhs-video-home\scripts\get_xhs_video_links.py "PROFILE_URL" --count 5
```

Warn if a command contains Chinese smart quotes like `”`, because PowerShell may parse them incorrectly.
