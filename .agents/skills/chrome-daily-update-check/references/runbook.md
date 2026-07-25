# Chrome Daily Update Runbook

## 1. Prepare Creator Input

Run from `E:\projects\codexProjects\AI博主爬取`:

```powershell
@'
import json, pathlib, types
import download_bili_following_latest as bili
import download_douyin_latest as douyin

cfg = bili.load_config()
out = pathlib.Path("downloads/manifests") / f"{bili.ts_slug()}-chrome-daily-creators.json"
payload = {
    "bili": bili.load_creators(cfg, None),
    "douyin": douyin.load_creators(types.SimpleNamespace(
        from_feishu=True, creator_url=None, creators=[], max_creators=None,
        skip_bili_linked_creators=False,
    )),
}
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"path": str(out), "summary": {k: len(v) for k, v in payload.items()}}, ensure_ascii=False, indent=2))
'@ | python -
```

## 2. Run Chrome Producers

Load `chrome:control-chrome`, read `browser.documentation()`, and use `node_repl`.

Use one tab when possible, but if a combined call hits the tool timeout, run each platform producer separately. Always call:

```js
await browser.nameSession("AI crawler Chrome daily producers");
```

Use timestamped output paths:

```js
var fsDaily = await import("node:fs/promises");
var projectRoot = "E:/projects/codexProjects/AI博主爬取";
var creators = JSON.parse(await fsDaily.readFile("<creator-json>", "utf8"));
var tab = await browser.tabs.new();

var biliMod = await import(`file:///E:/projects/codexProjects/AI%E5%8D%9A%E4%B8%BB%E7%88%AC%E5%8F%96/.agents/skills/bili-daily-update-check/scripts/bilibili_chrome_latest_helper.mjs?ts=${Date.now()}`);
var douyinMod = await import(`file:///E:/projects/codexProjects/AI%E5%8D%9A%E4%B8%BB%E7%88%AC%E5%8F%96/.agents/skills/douyin-chrome-browser-manifest/scripts/douyin_chrome_manifest_helpers.mjs?ts=${Date.now()}`);
var bili = await biliMod.collectBiliExternalManifest({
  tab, creators: creators.bili, limit: 1,
  outputPath: `${projectRoot}/downloads/manifests/<slug>-bili-chrome-latest-daily.json`
});

var douyin = await douyinMod.collectDouyinExternalManifest({
  tab, creators: creators.douyin, limit: 1,
  outputPath: `${projectRoot}/downloads/manifests/<slug>-douyin-chrome-browser-results.json`
});

nodeRepl.write(JSON.stringify({
  bili: { outputPath: bili.outputPath, summary: bili.summary },
  douyin: { outputPath: douyin.outputPath, summary: douyin.summary }
}, null, 2));
```

Finalize Chrome tabs after producer/comment work:

```js
await browser.tabs.finalize({ keep: [] });
```

## 3. Bilibili Section

```powershell
python .\download_bili_following_latest.py --only-today --retries 1 --videos-per-creator 1 --external-browser-manifest <bili-chrome-manifest>
```

If downloaded successes exist:

```powershell
python .\postprocess_bili_videos.py --latest-download-manifest --model large-v3-turbo --device cuda
```

Then read each new `postprocess/speech-clean.txt` and write `内容摘要` and `关键要点` using `postprocess_bili_videos.update_video_record()`.

Load `video-transcript-doc-writer`, create curation JSON, and publish:

```powershell
python .\publish_transcript_docs_to_feishu.py --record-id <record_id> --update-existing --curation-file <curation-json> --manifest-output <doc-manifest-json>
```

For Bilibili comments, use the Chrome helper to write local JSONL, then sync the representative subset to Feishu:

```powershell
python .\.agents\skills\chrome-daily-update-check\scripts\sync_bili_chrome_comments_to_feishu.py --download-manifest <bili-latest-download.json> --chrome-comments-manifest <bilibili-comments-chrome-manifest.json> --max-comment-table-rows 30
```

## 4. Douyin Section

```powershell
python .\download_douyin_latest.py --from-feishu --videos-per-creator 1 --external-browser-manifest <douyin-chrome-manifest> --transcribe --model large-v3-turbo --device cuda
python .\sync_douyin_to_feishu.py --manifest <douyin-latest-download.json> --include-existing-bili-creators
python .\enrich_douyin_feishu.py
```

For newly created video rows with `清洗文案路径`, read the cleaned transcript yourself and improve `内容摘要` / `关键要点` when local extractive output is rough.

Publish transcript docs for new rows with transcripts. Use curation JSON when produced; otherwise report that default publisher output was used.

## 5. Xiaohongshu Section

```powershell
python .\download_xiaohongshu_latest.py --from-feishu --videos-per-creator 1 --limit 3 --skill-timeout 600
```

This is the default Xiaohongshu route. It calls the active `.agents/skills/xhs-video-home/scripts/download_home_videos.py` batch mode. Do not run `check-deps.mjs` before this section: the skill opens one visible discovery tab, visits each creator homepage at most once with paced interactions, writes complete signed URLs to `*-xiaohongshu-url-discovery.json`, and only then downloads the collected queue. Ordinary extraction failures continue; security verification or frequency-control signals stop remaining discovery while preserving already queued downloads. Do not use either deprecated skill or `--external-browser-manifest` unless explicitly debugging the legacy path.

If downloaded successes exist:

```powershell
python .\sync_xiaohongshu_to_feishu.py --manifest <xiaohongshu-latest-download.json>
python .\postprocess_platform_videos.py --platform 小红书 --latest-xiaohongshu-download-manifest --model large-v3-turbo --device cuda
```

Then read usable `postprocess/speech-clean.txt`, write `内容摘要` / `关键要点`, create curation JSON with `video-transcript-doc-writer`, and publish transcript docs.

Do not run Xiaohongshu full comments in the daily workflow. The old `xiaohongshu-video-comments-download` skill is deprecated under `.agents/skills/废弃/`; only reintroduce comment crawling after an active replacement has been restored or explicitly requested and validated. Report `Security Verification`, `Request too frequent`, repeated no-MP4 results, or URL validation failures as platform/browser-state failures.

## 6. YouTube Section

Run the independent YouTube section after Xiaohongshu:

```powershell
python .\download_youtube_latest.py --videos-per-creator 3 --recent-days 7 --retries 1
```

If downloaded successes exist:

```powershell
python .\postprocess_platform_videos.py --platform YouTube --download-manifest <youtube-latest-download.json> --model large-v3-turbo --device cuda --language en
```

The downloader scans only `/videos`, caps media at 1080p, and prefers original-language captions such as `en-orig`. Read each usable `postprocess/speech-clean.txt`, write `内容摘要` / `关键要点`, create curation JSON with `video-transcript-doc-writer`, and publish the transcript document. Do not run Chrome preflight, Shorts, live-stream, or full-comment workflows for YouTube.

## 7. Cross-Platform Content Reconciliation

After every platform section has finished writing its video records, run:

```powershell
python .\sync_content_works.py --recent-days 14
```

This step is metadata-only and must not download media. It may auto-link publications only when their linked creator rows share the same non-empty `跨平台主体标识`; title, local transcript/description text, publish time, and duration are supporting signals. Keep lower-confidence candidates in `pending_confirmation`. Verify the newest `*-content-work-sync.json`, snapshot-link repairs, and failures.

## 8. Verification Checklist

Verify:

- Latest platform download/sync/postprocess/comment manifests and summaries.
- Success local files: video, metadata, description, cover, transcript, snapshot as applicable.
- Duplicate `平台视频ID` counts are zero per platform.
- `爬取任务日志` rows exist for scripts that write task logs.
- Transcript-doc manifests summarize created/updated/skipped/failed.
- Xiaohongshu `note-snapshot.json` contains no `xsec`, cookie, or token-like fields.
- YouTube records have one stable Channel ID, one Video ID, original-caption provenance when available, and no duplicate `平台 + 平台视频ID`.
- The newest content-work sync manifest has no failures and reports `auto_linked`, `pending_confirmation`, `single_platform`, and snapshot-link repairs.

Use final Chinese report sections for:

- Bilibili downloaded / failed / skipped_existing / skipped_not_today / created_video_records / created_metric_snapshots / postprocess / content updates / docs / comments / manifests / task-log ids.
- Douyin creators considered / downloaded / skipped_existing / failed / transcribed / sync / enrichment / docs / duplicate checks / task-log ids / visible-comment limitations.
- Xiaohongshu creators considered / downloaded / skipped_existing / failed / sync / postprocess / docs / duplicate checks / task-log ids / anti-risk failures / failure examples.
- YouTube creators considered / downloaded / metrics_only / skipped_existing / skipped_not_recent / failed / created records / initial and checkpoint snapshots / original-caption source / docs / duplicate checks / manifest.
