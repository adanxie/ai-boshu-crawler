import argparse
import json
import pathlib
import sys
import types


ROOT = pathlib.Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import postprocess_bili_videos as postprocess
import sync_bilibili_comments_to_feishu as sync


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--download-manifest", required=True)
    parser.add_argument("--chrome-comments-manifest", required=True)
    parser.add_argument("--max-comment-table-rows", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-view-update", action="store_true")
    args = parser.parse_args()

    config = sync.base.load_config()
    comments_table_id = sync.ensure_comment_table(config)
    config = sync.base.load_config()
    sync.ensure_video_insight_fields(config)
    content_view_id = None if args.skip_view_update else sync.update_content_view(config)

    download_manifest = pathlib.Path(args.download_manifest).resolve()
    chrome_manifest = pathlib.Path(args.chrome_comments_manifest).resolve()
    chrome_data = json.loads(chrome_manifest.read_text(encoding="utf-8"))
    bvids = sync.bvids_from_download_manifest(str(download_manifest))
    rows = sync.load_video_rows(config, bvids=bvids)
    rows_by_bvid = {sync.ps.video_platform_id(row): row for row in rows}

    started_at = sync.now_str()
    manifest_path = sync.MANIFEST_ROOT / f"{sync.ts_slug()}-bili-comments-sync-chrome.json"
    manifest = {
        "started_at": started_at,
        "source": "chrome_plugin",
        "source_download_manifest": str(download_manifest),
        "chrome_comments_manifest": str(chrome_manifest),
        "max_comment_table_rows": args.max_comment_table_rows,
        "content_view_id": content_view_id,
        "successes": [],
        "failures": [],
        "dry_run": args.dry_run,
    }
    sync.write_json(manifest_path, manifest)

    writer_args = types.SimpleNamespace(
        max_comment_table_rows=args.max_comment_table_rows,
        dry_run=args.dry_run,
    )
    output_root = pathlib.Path(chrome_data.get("output_dir") or chrome_manifest.parent)

    for item in chrome_data.get("results") or []:
        bvid = str(item.get("bvid") or "")
        row = rows_by_bvid.get(bvid)
        if not row:
            manifest["failures"].append({"bvid": bvid, "error": "cannot map Chrome comment result to Feishu video row"})
            continue
        output_path = output_root / bvid / "comments.jsonl"
        try:
            result = sync.write_comments_for_video(
                config,
                comments_table_id,
                row,
                output_path,
                sync.now_str(),
                writer_args,
                item,
            )
            manifest["successes"].append(result)
        except Exception as exc:
            manifest["failures"].append({"bvid": bvid, "record_id": row.get("_record_id"), "error": str(exc)[-2000:]})

    for failure in chrome_data.get("failures") or []:
        manifest["failures"].append(failure)

    manifest["ended_at"] = sync.now_str()
    manifest["summary"] = {
        "processed": len(manifest["successes"]),
        "failed": len(manifest["failures"]),
        "fetched_rows": sum(item.get("fetched_rows", 0) for item in manifest["successes"]),
        "new_rows": sum(item.get("new_rows", 0) for item in manifest["successes"]),
    }
    sync.write_json(manifest_path, manifest)

    if not args.dry_run:
        failures_summary = "; ".join(
            f"{f.get('bvid')}: {str(f.get('error', ''))[:80]}" for f in manifest["failures"][:10]
        )
        postprocess.create_task_log_with_retry(
            config,
            started_at,
            manifest["ended_at"],
            len(manifest["successes"]),
            len(manifest["failures"]),
            manifest_path,
            failures_summary,
            task_name="同步 B 站视频评论",
            task_type="评论采集",
            target_scope=f"飞书视频表：Chrome插件 {download_manifest.name}",
        )

    print(json.dumps({"manifest": str(manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
