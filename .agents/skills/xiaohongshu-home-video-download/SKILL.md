---
name: xiaohongshu-home-video-download
description: Download the latest one or three video notes from a Xiaohongshu user profile into this project's downloads/xiaohongshu artifact shape. Use when the user provides a 小红书/Xiaohongshu user homepage and wants the newest video note(s), local media, note snapshot, resource metadata, and a project-compatible latest-download manifest.
---

# Xiaohongshu Home Video Download

This is the merged Xiaohongshu profile-video skill for `AI博主爬取`.

It combines the two lower-level abilities:

- `xhs-video-links`: open a normal visible logged-in Chrome/CDP target and extract current `/explore/` note links through web-access operations on that target.
- `xhs-video-resource-download`: pass each note URL to `JoeanAmier/XHS-Downloader`, verify MP4 output, extract audio, probe metadata, hash media, and write a resource manifest.

## Use This Skill For

- Input: a Xiaohongshu user profile URL, for example `https://www.xiaohongshu.com/user/profile/<user_id>`.
- Output: the latest `1` or `3` video notes in the project format under `downloads/xiaohongshu/<creator_key>/<note_id>/`.
- Project integration: a `downloads/manifests/*-xiaohongshu-latest-download.json` file whose `successes[]` entries are consumable by `sync_xiaohongshu_to_feishu.py` and `postprocess_platform_videos.py`.

## Preconditions

- Chrome with the user's Xiaohongshu login state should be running with DevTools on port `9222`.
- The project-local web-access proxy should be healthy. For Xiaohongshu profile extraction, use the active visible-target path; do not use Playwright whole-browser attachment or the proxy background `/new` path.
- `uv`, `ffmpeg`, and `ffprobe` must be available in `PATH`.
- `JoeanAmier/XHS-Downloader` must be available at the default `E:\projects\codexProjects\test\XHS-Downloader`, or pass `--downloader-dir`.
- Do not print, export, or persist cookies or raw `xsec_token` values. The skill passes current note URLs to the downloader in memory; manifests remove `xsec_token`.

Stop after a security verification, request-frequency prompt, or repeated no-MP4 result. Do not retry-loop against Xiaohongshu.

## Quick Commands

Download the latest video from one profile:

```powershell
python .agents\skills\xiaohongshu-home-video-download\scripts\download_home_videos.py "https://www.xiaohongshu.com/user/profile/USER_ID" --count 1
```

Download the latest three videos:

```powershell
python .agents\skills\xiaohongshu-home-video-download\scripts\download_home_videos.py "https://www.xiaohongshu.com/user/profile/USER_ID" --count 3
```

Dry-run selection and write snapshots only:

```powershell
python .agents\skills\xiaohongshu-home-video-download\scripts\download_home_videos.py "https://www.xiaohongshu.com/user/profile/USER_ID" --count 3 --skip-download
```

Compatibility wrapper used by `download_xiaohongshu_latest.py`:

```powershell
node .agents\skills\xiaohongshu-home-video-download\scripts\download-home-video.mjs "https://www.xiaohongshu.com/user/profile/USER_ID" --output "downloads\xiaohongshu\xhs_USER_ID" --index 1 --limit 20
```

## Selection Rules

- The default selection strategy is `note_id_timestamp_desc`, inferred from the first 8 hex characters of each note id. This avoids treating pinned older notes as the newest video.
- Pass `--profile-order` only when the user explicitly wants the raw visible profile order.
- The script inspects `--profile-limit` notes, defaults to `20`, but by default it only attempts the newest `--count` selected candidates.
- If a selected note produces no usable MP4, it is recorded in `failures[]`. Pass `--fill-count` only when the desired meaning is "download N successful videos, filling from later candidates after failures."

## Outputs

Each downloaded note folder is:

```text
downloads/xiaohongshu/<creator_key>/<note_id>/
  video.mp4
  audio.m4a
  metadata.json
  xhs_detail.json
  ffprobe.json
  manifest.json
  hashes.sha256
  note-content.txt
  note-snapshot.json
  source_download/
```

The top-level latest-download manifest contains:

- `platform: "xiaohongshu"`
- `successes[]`: project-compatible entries with `creator`, `note_id`, `note_url`, `note_dir`, `snapshot_file`, `content_path`, `video_path`, `metadata_path`, `resource_pack_manifest`, `inferred_created_at`, and selection metadata.
- `would_download[]`: same shape for `--skip-download`.
- `failures[]`: bounded errors with sanitized URLs and manifest paths.
- `summary`: `downloaded`, `would_download`, `failed`, `dry_run`.

After a successful run, use:

```powershell
python .\sync_xiaohongshu_to_feishu.py --manifest .\downloads\manifests\YYYYMMDD-HHMMSS-xiaohongshu-latest-download.json --dry-run
```

Then postprocess already-synced videos through:

```powershell
python .\postprocess_platform_videos.py --platform 小红书 --latest-xiaohongshu-download-manifest --max-videos 1
```

## Notes

- `note-snapshot.json` contains the note caption/body text from Xiaohongshu metadata. It is not a speech-to-text transcript.
- Full comments are intentionally outside this merged fast media path. Keep comments as a separate stage unless the user explicitly asks for them.
- Use English quotes in PowerShell commands. Chinese smart quotes can break argument parsing.
