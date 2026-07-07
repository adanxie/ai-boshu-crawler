---
name: xiaohongshu-home-video-download
description: Download the newest video note(s) from a Xiaohongshu creator homepage into this project's downloads/xiaohongshu artifact and latest-download manifest shape.
---

# Xiaohongshu Home Video Download

Use this when the input is a Xiaohongshu creator homepage and the expected result is local video artifacts plus a project-compatible `*-xiaohongshu-latest-download.json` manifest.

This is a deterministic two-step workflow:

1. Open the logged-in Chrome/CDP profile page and select video note URL(s).
2. Download each selected note URL, then write media files, metadata, note snapshot, hashes, and the project manifest.

## Command

From the project root:

```powershell
python .agents\skills\xiaohongshu-home-video-download\scripts\download_home_videos.py "https://www.xiaohongshu.com/user/profile/USER_ID" --count 1
```

Common options:

- `--count 3`: process three selected videos.
- `--skip-download`: dry-run selection and snapshots only.
- `--index N`: start from the Nth selected candidate.
- `--profile-limit N`: inspect more or fewer profile notes; default is `20`.
- `--profile-order`: use raw visible profile order. Do not use this for daily latest-video checks unless explicitly requested.
- `--fill-count`: keep trying later candidates until enough successful downloads are produced.
- `--downloader-dir <path>`: override the local `XHS-Downloader` checkout.

The Node wrapper used by `download_xiaohongshu_latest.py` is:

```powershell
node .agents\skills\xiaohongshu-home-video-download\scripts\download-home-video.mjs "https://www.xiaohongshu.com/user/profile/USER_ID" --output "downloads\xiaohongshu\xhs_USER_ID" --index 1 --limit 20
```

## Rules

- Chrome must already be running with the user's Xiaohongshu login state and DevTools on port `9222`.
- Keep current signed note URLs available for the local downloader path, but the persisted manifest should remove `xsec_token`.
- Default selection is `note_id_timestamp_desc`, inferred from the first 8 hex characters of the note id. This avoids treating pinned older notes as latest.
- Stop on Xiaohongshu security verification, request-frequency prompts, or repeated no-MP4 results. Do not retry-loop through anti-risk pages.
- `note-snapshot.json` stores Xiaohongshu note caption/body metadata. It is not an audio transcript.
- Xiaohongshu comments are outside this workflow.

## Output

Successful downloads are written under:

```text
downloads/xiaohongshu/<creator_key>/<note_id>/
```

The latest-download manifest is written under:

```text
downloads/manifests/*-xiaohongshu-latest-download.json
```

The manifest must include enough fields for `sync_xiaohongshu_to_feishu.py` and `postprocess_platform_videos.py`, including creator info, `note_id`, sanitized `note_url`, local video/audio/metadata paths, note snapshot path, content path, resource manifest path, selection metadata, and summary counts.
