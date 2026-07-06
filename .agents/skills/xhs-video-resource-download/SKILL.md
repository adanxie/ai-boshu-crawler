---
name: xhs-video-resource-download
description: Download Xiaohongshu/RedNote video notes with JoeanAmier/XHS-Downloader and produce a resource pack containing the MP4 video, extracted audio, ffprobe metadata, SHA256 hashes, and manifest. Use when the user provides a Xiaohongshu note/video URL and asks to download, save, export, inspect, or package the video and related media resources.
---

# XHS Video Resource Download

## Overview

Use this skill when the input is a Xiaohongshu/RedNote note URL and the expected output is a concrete media resource pack. The bundled script calls the local `JoeanAmier/XHS-Downloader` checkout, verifies the downloaded MP4, extracts audio with `ffmpeg`, probes media details with `ffprobe`, and writes a manifest with file paths and hashes.

This skill is for direct note/video URLs such as `/explore/...`, `/discovery/item/...`, or a profile URL that already includes a note id. It is not the bare profile latest-video detector; use the project profile-detection wrapper first when the input is only a creator homepage.

## Quick Start

From the workspace root:

```powershell
python .agents\skills\xhs-video-resource-download\scripts\download_resource_pack.py "<xiaohongshu-note-url>" --output-root xhs-video-resource-packs
```

From any other working directory, call the script by absolute path:

```powershell
python E:\projects\codexProjects\AI博主爬取\.agents\skills\xhs-video-resource-download\scripts\download_resource_pack.py "<xiaohongshu-note-url>" --output-root xhs-video-resource-packs
```

Optional flags:

```powershell
python .agents\skills\xhs-video-resource-download\scripts\download_resource_pack.py "<xiaohongshu-note-url>" --downloader-dir E:\projects\codexProjects\test\XHS-Downloader --output-root xhs-video-resource-packs --audio-format m4a
```

## Inputs

- `url`: Required. A direct Xiaohongshu note/video URL.
- `--downloader-dir`: Optional. Path to `JoeanAmier/XHS-Downloader`; defaults to `E:\projects\codexProjects\test\XHS-Downloader`, then falls back to the nearest `XHS-Downloader` folder in or above the current workspace.
- `--output-root`: Optional. Root folder for generated resource packs; defaults to `xhs-video-resource-packs`.
- `--audio-format`: Optional. `m4a`, `mp3`, or `wav`; defaults to `m4a`.

Do not print, export, or persist cookie values. The default workflow uses no cookie. A full fresh note URL with its current query parameters is preferred because older Xiaohongshu URLs can be rate-limited or invalidated.

## Outputs

Each run creates one timestamped resource-pack folder containing:

- `video.mp4`: canonical copy of the downloaded MP4.
- `audio.m4a`, `audio.mp3`, or `audio.wav`: extracted audio when the video has an audio stream.
- `xhs_detail.json`: records exported from `source_download/ExploreData.db`, including title, description, tags, publish time, author, like/comment/collect/share counts, and download URL.
- `metadata.json`: normalized media metadata from `ffprobe`.
- `ffprobe.json`: raw `ffprobe` JSON output.
- `manifest.json`: status, source URL, command result, paths, hashes, verification flags, and `xhs_detail.video_copy`.
- `hashes.sha256`: SHA256 entries for emitted media files.
- `source_download/`: original `XHS-Downloader` output, including its recorded data database when enabled.

`xhs_detail.video_copy.description` is the Xiaohongshu note caption/body text from `作品描述`. It is not a speech-to-text transcript of the video's audio.

## Verification

Treat a run as successful only when:

- `manifest.json` has `"status": "success"`.
- `manifest.json` has `"video": {"looks_like_mp4": true, ...}`.
- `manifest.json` has `xhs_detail.path` and `xhs_detail.video_copy`.
- `metadata.json` includes at least one video stream.
- The reported `video.mp4` and audio path exist on disk.

If Xiaohongshu returns security verification, request-too-frequent, or no usable MP4, stop and report the manifest path. Do not retry-loop against the platform.
