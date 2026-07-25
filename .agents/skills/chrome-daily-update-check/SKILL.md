---
name: chrome-daily-update-check
description: Run the AI blogger crawler daily update check for Bilibili, Douyin, Xiaohongshu, and YouTube with Chrome producers only where required, the merged Xiaohongshu profile-video skill, and the yt-dlp YouTube adapter. Use when the user asks to run daily updates, 日更检查, 今日增量, or cross-platform crawler checks while keeping Feishu writes under the configured user profile.
---

# Chrome Daily Update Check

Use this skill only in `E:\projects\codexProjects\AI博主爬取`.

This is the top-level daily orchestration skill. It does not replace the platform scripts. It coordinates active browser producer helpers where applicable, then hands off to the existing download, Feishu sync, postprocess, transcript-doc, and verification scripts.

## Required Context

- Load the bundled `chrome:control-chrome` skill before controlling Chrome.
- Load `video-transcript-doc-writer` before generating any transcript curation JSON.
- Read `references/runbook.md` before running a full daily workflow or changing this orchestration.

## Hard Rules

- Use the Codex Chrome plugin for active browser producer steps. Do not use `web-access` CDP proxy or manual CDP prechecks for those producer steps.
- For Xiaohongshu video downloads, use `download_xiaohongshu_latest.py` with the active `xhs-video-home` skill by default. Do not use either deprecated skill under `.agents/skills/废弃/`, and do not use `collectXiaohongshuChromeVideoManifest` / `--external-browser-manifest` unless explicitly debugging the legacy Chrome-helper flow.
- Keep Bilibili, Douyin, Xiaohongshu, and YouTube portions isolated: separate manifests, output roots, command runs, and report sections.
- Keep Feishu writes under the configured user profile; the project scripts use `--as user`.
- Do not print, export, persist, or report cookies or request headers. The Xiaohongshu URL discovery manifest intentionally persists complete signed note URLs, including `xsec_token`, as its local single source of truth; reports should still show paths and counts rather than URL internals.
- Do not run the generic `check-deps.mjs` preflight before Xiaohongshu. Its one visible discovery tab is the only CDP session initialization for that platform.
- Do not run a Chrome/CDP preflight for YouTube. Use `download_youtube_latest.py`, which requires the pinned `yt-dlp`, matching `yt-dlp-ejs`, and Node.js runtime.
- YouTube daily ingestion only covers `/videos` long-form uploads. Do not add Shorts, live streams, or full YouTube comments to the daily flow.
- Do not run full Douyin or Xiaohongshu comment crawling in the daily flow unless the user explicitly requests it.
- Xiaohongshu comments are not part of the default daily path. The old `xiaohongshu-video-comments-download` skill is under `.agents/skills/废弃/`; do not call it from daily automation unless the user explicitly asks and the comment skill has first been restored or replaced.
- If Bilibili comment sync fails, report it as non-blocking and keep earlier Bilibili outputs.

## Platform Producers

Use the existing project-local helpers:

- Bilibili latest videos: `.agents/skills/bili-daily-update-check/scripts/bilibili_chrome_latest_helper.mjs`
- Bilibili comments: `.agents/skills/bilibili-comments/scripts/bilibili_chrome_comments_helper.mjs`
- Douyin latest videos: `.agents/skills/douyin-chrome-browser-manifest/scripts/douyin_chrome_manifest_helpers.mjs`
- Xiaohongshu latest video notes: `download_xiaohongshu_latest.py` -> `.agents/skills/xhs-video-home/scripts/download_home_videos.py` batch mode. It first writes all successfully discovered signed URLs, then downloads that queue without reopening creator profiles.
- YouTube latest long-form videos: `download_youtube_latest.py` -> `yt-dlp` channel `/videos`, with original-language captions and a 1080p media cap.

## Execution Shape

1. Generate a creator input JSON under `downloads/manifests/`.
2. Use Chrome plugin + `node_repl` to write platform Chrome manifests.
3. Run Bilibili and Douyin Python scripts with their Chrome manifests; run Xiaohongshu through `download_xiaohongshu_latest.py` without `--external-browser-manifest`; then run YouTube independently through `download_youtube_latest.py`.
4. For newly transcribed videos, read `speech-clean.txt` yourself before writing `内容摘要` and `关键要点`.
5. Use `video-transcript-doc-writer` to create curation JSON when producing readable transcript documents.
6. Verify manifests, local files, duplicate `平台视频ID`, and task-log rows.
7. After all platform video rows have been written, run `sync_content_works.py --recent-days 14` once to reconcile high-confidence cross-platform publications into `内容作品`. This step must not download media and must not auto-link without a shared non-empty `跨平台主体标识`.
8. Verify the content-work manifest, including `auto_linked`, `pending_confirmation`, snapshot-link repairs, and failures.
9. Report in Chinese with platform-isolated counts and manifest paths.

## Runbook

See `references/runbook.md` for the exact commands, REPL snippets, comment-sync helper, and verification checklist.
