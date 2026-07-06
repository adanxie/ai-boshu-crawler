---
name: single-video-to-feishu
description: Download and parse one Bilibili, Douyin, or Xiaohongshu video URL into this project's Feishu 视频 table. Use when the user provides a single B站/Bilibili BV video link, 抖音/Douyin video link, or 小红书/Xiaohongshu note/video link and asks to add it to the 视频表, 入库, 同步到 Feishu, or create/update a 视频 table row directly from that URL.
---

# Single Video To Feishu

## Scope

Use this skill for exactly one video URL. It detects the platform, downloads or parses local artifacts into `downloads/favorites/<platform>/<platform_id>/`, writes a synthetic favorites-run manifest, reuses `sync_favorites_to_feishu.py` to create or update the normal Feishu `视频` table row by `平台 + 平台视频ID`, then completes the post-download pipeline: transcript postprocess, platform enrichment, transcript-doc curation/publish, and final Base readback.

Do not use this skill for creator-homepage daily checks, favorite-folder batch runs, or comment-only exports. Use the platform daily skills, `favorites-runner`, or comment skills for those workflows.

## Command

From `E:\projects\codexProjects\AI博主爬取`:

```powershell
python .agents\skills\single-video-to-feishu\scripts\single_video_to_feishu.py "VIDEO_URL"
```

The command runs the machine-executable follow-up stages first:

1. `postprocess_platform_videos.py --record-id <视频记录ID>` extracts/reuses audio or subtitles, runs ASR when needed, and writes `音频文件路径`, `音频状态`, `原始文案路径`, `清洗文案路径`, and `转写状态`.
2. For Douyin rows with a transcript, `enrich_douyin_feishu.py --aweme-id <aweme_id>` backfills `内容摘要`, `关键要点`, comment-state fields, and available creator counters.
3. Transcript-doc publishing requires a curation JSON created with `video-transcript-doc-writer`. If `--curation-file` is not supplied, the command writes a `*-single-video-curation-request-<record_id>.json` manifest and reports `transcript_doc=pending_curation`; this is an intermediate handoff to the agent, not a finished run.
4. Final verification reads the Feishu `视频` row and reports whether downloaded files, transcript paths, enrichment fields, and doc URL are present.

## Agent Completion Loop

This skill is complete only at the agent workflow level, not by stopping at the first Python command. Mirror the current daily automation pattern:

1. Run the command above.
2. If `transcript_doc=pending_curation` or `curation_request` is present, immediately load and follow `.agents\skills\video-transcript-doc-writer\SKILL.md`.
3. Read the `curation_request` JSON and the referenced `source_transcript_path` directly.
4. Write a curation JSON under `downloads/manifests/` using the `video-transcript-doc-writer` schema. The readable version must preserve the cleaned transcript's original order, meaning, and speaking style. It must not be a third-person summary, commentary article, or expanded `内容摘要` / `关键要点`. Avoid repeated framing like `作者认为`, `作者说`, or `作者开场说`.
5. Resume the same run without re-downloading:

```powershell
python .agents\skills\single-video-to-feishu\scripts\single_video_to_feishu.py --resume-run-manifest <run-manifest> --curation-file <curation-json>
```

6. Verify the resumed output reports a transcript doc manifest and `verification.ok=true`.

Do not publish transcript docs without a curation JSON unless the user explicitly accepts the uncurated fallback. Do not report the skill as complete while it is still in `pending_curation`.

Dry-run the Feishu write while still downloading local artifacts:

```powershell
python .agents\skills\single-video-to-feishu\scripts\single_video_to_feishu.py "VIDEO_URL" --dry-run
```

Only prepare local artifacts and manifests, without calling Feishu sync or follow-up stages:

```powershell
python .agents\skills\single-video-to-feishu\scripts\single_video_to_feishu.py "VIDEO_URL" --no-sync
```

## Platform Notes

- Bilibili: prefer a final `https://www.bilibili.com/video/BV...` URL. `b23.tv` redirects and `av...` URLs are resolved when possible. Bilibili comments are skipped by default; pass `--bili-comment-limit N` only when the user explicitly wants a small local top-level comment sample.
- Douyin: prefer a final `https://www.douyin.com/video/<aweme_id>` URL. Short links are resolved through the existing logged-in Chrome/CDP path when the aweme id is not present. The download wrapper's `--douyin-transcribe` is still off by default because the normal full pipeline now transcribes through `postprocess_platform_videos.py` after the Feishu row exists.
- Xiaohongshu: provide a direct note/video URL containing `/explore/<note_id>` or `/discovery/item/<note_id>`. The skill uses `xhs-video-resource-download` and stores sanitized note URLs; do not paste or commit signed URLs with `xsec_token`.

## Outputs

The script prints JSON with:

- `favorites_manifest`: synthetic input manifest for `sync_favorites_to_feishu.py`
- `download_manifest`: local download result manifest
- `sync_manifest`: Feishu sync result manifest, unless `--no-sync`
- `postprocess_manifest`: transcript postprocess manifest, when run
- `douyin_enrich_manifest`: Douyin enrichment manifest, when run
- `transcript_doc_manifest`: transcript doc publish manifest, when a `--curation-file` is supplied
- `curation_request`: request manifest for `video-transcript-doc-writer`, when curation is still needed
- `verification`: final Feishu row readback checks
- `summary`: platform, platform video id, record id, created/updated/skipped counts, follow-up statuses

Treat the run as fully successful only when the local download result has `returncode=0`, the sync manifest reports either `created_videos=1` or `updated_videos=1`, postprocess has either produced a transcript or deliberately marked `无需转写`, Douyin enrichment has run when a Douyin transcript exists, transcript doc publishing has created/updated `视频口播稿` when a transcript exists, and `verification.ok=true`. A `pending_curation` result means the agent must continue with `video-transcript-doc-writer` before reporting completion.

## Scheduled Workflow Reference

This mirrors the active daily automation and `chrome-daily-update-check` runbook:

- Machine scripts download/sync/postprocess/enrich.
- The Codex agent reads `speech-clean.txt` itself before writing human-facing fields or transcript docs.
- `video-transcript-doc-writer` is mandatory before producing curation JSON.
- The publisher receives `--curation-file`; default uncurated publishing is not the normal success path for this skill.
