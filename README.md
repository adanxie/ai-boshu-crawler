# AI博主爬取

Local ingestion scripts for tracking AI creators on Bilibili, Douyin, Xiaohongshu, and YouTube, downloading recent videos, creating transcript artifacts, and syncing selected metadata back to Feishu Base.

## What Is Included

- `download_bili_following_latest.py`: load tracked Bilibili creators from Feishu Base, download latest videos, collect first-stage metadata, and write task records.
- `postprocess_bili_videos.py`: backfill Bilibili subtitles or Whisper transcripts for local downloads.
- `postprocess_platform_videos.py`: platform-neutral transcript post-processing for downloaded videos that already have Feishu video records.
- `sync_bilibili_comments_to_feishu.py`: fetch and sync representative Bilibili comments into Feishu.
- `download_douyin_latest.py`: download latest videos from configured Douyin creators.
- `sync_douyin_to_feishu.py`: sync local Douyin download artifacts into Feishu.
- `enrich_douyin_feishu.py`: backfill Douyin insight fields from local artifacts.
- `download_xiaohongshu_latest.py`: read tracked Xiaohongshu creators from Feishu and download latest video notes through the project-local skill.
- `download_youtube_latest.py`: discover tracked YouTube channels through their `/videos` tab, ingest recent long-form videos, original captions, metadata, and initial metrics.
- `sync_xiaohongshu_to_feishu.py`: sync Xiaohongshu local artifacts into Feishu video records.
- `sync_xiaohongshu_comments_to_feishu.py`: fetch Xiaohongshu video-note comments into local files, with bounded optional Feishu comment-table writes.
- `publish_transcript_docs_to_feishu.py`: create Feishu docs from local transcripts and write document URLs back to Base.
- `migrate_cross_platform_metrics.py`: idempotently add the 内容作品 table and checkpoint fields.
- `sync_content_works.py`: conservatively group platform publications, revisit generated singleton works, and repair snapshot links.
- `refresh_video_metric_snapshots.py`: append independent T+3/T+7 or on-demand metric snapshots without downloading media.
- `query_content_metrics.py`: show one content work's cross-platform checkpoint data and explicit gaps.
- `.agents/skills/`: project-local Codex skills for repeated crawl/comment workflows.

## Feishu Base Field Model

- `博主` rows are single-platform accounts. `是否持续跟踪` is the row-level tracking switch.
- Creator account IDs use `平台用户ID`: Bilibili MID, Douyin SecUID, Xiaohongshu user ID, and YouTube Channel ID all live there.
- Video/note IDs use `平台视频ID`: Bilibili BVID, Douyin aweme_id, Xiaohongshu note_id, and YouTube Video ID all live there.
- `视频` and `视频评论` use `平台 + 平台视频ID` as the platform-neutral identity. Bilibili BVID values are stored in `平台视频ID`; there is no separate Feishu `BVID` field.
- `内容作品` is the cross-platform aggregate. The existing `视频` table remains one row per platform publication, and `视频数据快照` remains one row per publication/checkpoint.
- `跨平台主体标识` explicitly connects separate creator-account rows that belong to the same person. Similar nicknames alone are not treated as identity proof.
- Automatic grouping requires the same creator record or the same non-empty `跨平台主体标识`; title similarity alone can only produce a manual-review candidate.
- Blank `视频采集策略` values preserve the existing downloader behavior. Set Douyin, Xiaohongshu, or YouTube creator rows to `仅采集数据` only when media should be retained from another platform.
- Legacy creator fields such as `B站MID`, `抖音SecUID`, `小红书用户ID`, `抖音主页链接`, `小红书主页链接`, `抖音持续跟踪`, and `小红书持续跟踪` have been removed from the Feishu schema after migration to unified fields.

## Local Setup

1. Copy the example config and fill in local Feishu Base values:

   ```powershell
   Copy-Item .\feishu-base-config.example.json .\feishu-base-config.json
   ```

2. Make sure the external CLIs used by the workflows are available in your shell:

   - `python`
   - `lark-cli`
   - `ffmpeg`
   - `yt-dlp 2026.7.4` and the matching `yt-dlp-ejs`
   - `whisper` for ASR post-processing
   - `node >= 22` for CDP-based tools and YouTube EJS challenges

   Install the pinned YouTube dependencies without changing unrelated optional packages:

   ```powershell
   python -m pip install -r .\requirements-youtube.txt
   ```

3. Runtime outputs are intentionally ignored by git. Downloaded media, transcripts, manifests, browser profiles, QR codes, and local Feishu config stay on the local machine.

## Common Commands

Run the cross-platform latest-video workflow:

```powershell
python .\download_all_platform_latest.py --platform all
```

The orchestrator runs the project-local browser preflight before Bilibili and Douyin. Xiaohongshu and YouTube use their own discovery paths and intentionally skip it:

```powershell
node .\.agents\skills\web-access\scripts\check-deps.mjs
```

Use `--no-browser-preflight` or `--skip-browser-preflight` only when you intentionally want to bypass the shared Chrome CDP proxy refresh.

Run a bounded end-to-end pass that also invokes the shared post-download transcript postprocess:

```powershell
python .\download_all_platform_latest.py --platform all --postprocess --postprocess-max-videos 1
```

Run Bilibili latest-video ingestion only:

```powershell
python .\download_bili_following_latest.py --videos-per-creator 3
```

Run Bilibili transcript post-processing:

```powershell
python .\postprocess_bili_videos.py --model large-v3-turbo --device cuda
```

Run platform-neutral transcript post-processing for a Feishu video record:

```powershell
python .\postprocess_platform_videos.py --record-id <record_id> --model large-v3-turbo --device cuda
```

Run Douyin latest-video download:

```powershell
python .\download_douyin_latest.py --videos-per-creator 1
```

Add and test a YouTube creator, then ingest recent long-form videos:

```powershell
python .\add_creator_to_feishu.py --url "https://www.youtube.com/@danmartell" --dry-run
python .\add_creator_to_feishu.py --url "https://www.youtube.com/@danmartell"
python .\download_youtube_latest.py --max-creators 1 --max-total-videos 1 --recent-days 7
```

Migrate and run delayed metric checkpoints:

```powershell
python .\migrate_cross_platform_metrics.py --dry-run
python .\migrate_cross_platform_metrics.py
python .\sync_content_works.py --recent-days 14 --dry-run
python .\sync_content_works.py --recent-days 14
python .\refresh_video_metric_snapshots.py --dry-run
python .\refresh_video_metric_snapshots.py
```

Refresh or query one content work on demand:

```powershell
python .\refresh_video_metric_snapshots.py --live --work-record-id <content_work_record_id>
python .\query_content_metrics.py --work-record-id <content_work_record_id>
```

Preview transcript doc publishing without writing Feishu:

```powershell
python .\publish_transcript_docs_to_feishu.py --dry-run
```
