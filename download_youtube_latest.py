import argparse
import importlib.metadata
import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import add_creator_to_feishu as creator_add
import cross_platform_model as cross_model
import download_bili_following_latest as base
import platform_schema as ps


ROOT = Path(__file__).resolve().parent
DOWNLOAD_ROOT = ROOT / "downloads" / "youtube"
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
ARCHIVE_PATH = ROOT / "downloads" / "youtube-download-archive.txt"
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}
SUBTITLE_EXTS = {".vtt", ".srt", ".ttml", ".json3"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".avif"}


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


def ensure_dirs():
    DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    MANIFEST_ROOT.mkdir(parents=True, exist_ok=True)
    ARCHIVE_PATH.parent.mkdir(parents=True, exist_ok=True)
    ARCHIVE_PATH.touch(exist_ok=True)


def ytdlp_base_args():
    return ["yt-dlp", "--no-update", "--js-runtimes", "node"]


def precheck_dependencies():
    ytdlp = base.run_command(["yt-dlp", "--version"], timeout=30).stdout.strip()
    node = base.run_command(["node", "--version"], timeout=30).stdout.strip()
    ejs = importlib.metadata.version("yt-dlp-ejs")
    match = re.fullmatch(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", ytdlp)
    if not match or tuple(map(int, match.groups())) < (2026, 7, 4):
        raise RuntimeError(
            f"YouTube requires yt-dlp >= 2026.7.4; found {ytdlp or 'unknown'}"
        )
    node_match = re.match(r"v?(\d+)", node)
    if not node_match or int(node_match.group(1)) < 22:
        raise RuntimeError(f"YouTube EJS requires Node.js >= 22; found {node or 'unknown'}")
    return {"yt_dlp": ytdlp, "yt_dlp_ejs": ejs, "node": node}


def parse_json_output(stdout):
    text = str(stdout or "").strip()
    if not text:
        raise RuntimeError("yt-dlp returned no JSON")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"yt-dlp returned invalid JSON: {exc}") from exc


def plain_url(value):
    text = cross_model.cell_text(value).replace("&amp;", "&").strip()
    markdown = re.fullmatch(r"\[([^\]]+)\]\((https?://[^)]+)\)", text)
    if markdown:
        return markdown.group(2)
    match = re.search(r"https?://[^\s)\]]+", text)
    return match.group(0).rstrip(").,，。") if match else text


def channel_videos_url(value, channel_id):
    url = plain_url(value).rstrip("/")
    if not url or "youtube.com" not in url.lower():
        url = f"https://www.youtube.com/channel/{channel_id}"
    if re.search(r"/(?:videos|shorts|streams)$", url, flags=re.I):
        url = re.sub(r"/(?:shorts|streams)$", "/videos", url, flags=re.I)
        return url
    return f"{url}/videos"


def load_creators(config, max_creators=None):
    table_id = config["tables"]["creators"]["table_id"]
    available = base.field_names(config, table_id)
    desired = [
        "博主名称",
        "平台",
        "平台用户ID",
        "主页链接",
        "是否持续跟踪",
        cross_model.CREATOR_COLLECTION_STRATEGY_FIELD,
    ]
    rows = base.list_records(config, table_id, [field for field in desired if field in available])
    creators = []
    for row in rows:
        if not ps.has_platform(row.get("平台"), ps.PLATFORM_YOUTUBE):
            continue
        if not ps.creator_tracking_enabled(row, ps.PLATFORM_YOUTUBE):
            continue
        channel_id = ps.creator_platform_id(row, ps.PLATFORM_YOUTUBE)
        homepage = ps.creator_home_url(row, ps.PLATFORM_YOUTUBE)
        if not channel_id:
            channel_id = ps.infer_youtube_channel_id(homepage)
        if not channel_id:
            print(f"Skip YouTube creator without channel ID: {row.get('博主名称') or row.get('_record_id')}")
            continue
        creators.append(
            {
                "name": str(row.get("博主名称") or "").strip(),
                "channel_id": channel_id,
                "homepage": f"https://www.youtube.com/channel/{channel_id}",
                "videos_url": channel_videos_url(homepage, channel_id),
                "record_id": row["_record_id"],
                "collection_strategy": cross_model.cell_text(
                    row.get(cross_model.CREATOR_COLLECTION_STRATEGY_FIELD)
                ),
            }
        )
    if max_creators is not None:
        creators = creators[:max_creators]
    return creators


def existing_video_ids(config):
    table_id = config["tables"]["videos"]["table_id"]
    available = base.field_names(config, table_id)
    desired = [field for field in ["平台", "平台视频ID"] if field in available]
    rows = base.list_records(config, table_id, desired)
    return {
        ps.video_platform_id(row)
        for row in rows
        if ps.video_platform_id(row) and ps.has_platform(row.get("平台"), ps.PLATFORM_YOUTUBE)
    }


def list_latest_entries(creator, limit):
    result = base.run_command(
        [
            *ytdlp_base_args(),
            "--flat-playlist",
            "--playlist-end",
            str(limit),
            "--dump-single-json",
            creator["videos_url"],
        ],
        timeout=180,
    )
    payload = parse_json_output(result.stdout)
    payload_channel_id = str(payload.get("channel_id") or payload.get("id") or "").strip()
    if payload_channel_id and payload_channel_id != creator["channel_id"]:
        raise RuntimeError(
            f"YouTube channel mismatch: expected {creator['channel_id']}, got {payload_channel_id}"
        )
    entries = []
    for item in payload.get("entries") or []:
        video_id = str(item.get("id") or "").strip()
        if not re.fullmatch(r"[0-9A-Za-z_-]{11}", video_id):
            continue
        entries.append(
            {
                "platform_video_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "title": str(item.get("title") or "").strip(),
            }
        )
    if not entries:
        raise RuntimeError(f"YouTube videos tab returned no long-form videos for {creator['channel_id']}")
    return entries, result.stderr


def fetch_video_info(url):
    result = base.run_command(
        [
            *ytdlp_base_args(),
            "--no-playlist",
            "--skip-download",
            "--dump-single-json",
            url,
        ],
        timeout=180,
    )
    payload = parse_json_output(result.stdout)
    if not payload.get("id"):
        raise RuntimeError("YouTube video metadata did not expose a video ID")
    return payload, result.stderr


def published_at(info):
    timestamp = info.get("timestamp") or info.get("release_timestamp")
    if isinstance(timestamp, (int, float)):
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
    upload_date = str(info.get("upload_date") or "")
    if re.fullmatch(r"\d{8}", upload_date):
        return datetime.strptime(upload_date, "%Y%m%d").strftime("%Y-%m-%d 00:00:00")
    return None


def metrics_from_info(info):
    metrics = {
        "播放量": cross_model.compact_number_to_int(info.get("view_count")),
        "点赞量": cross_model.compact_number_to_int(info.get("like_count")),
        "评论数": cross_model.compact_number_to_int(info.get("comment_count")),
        "粉丝数快照": cross_model.compact_number_to_int(info.get("channel_follower_count")),
    }
    return {key: value for key, value in metrics.items() if value is not None}


def preferred_subtitle_languages(info):
    available = []
    for key in ("subtitles", "automatic_captions"):
        payload = info.get(key)
        if isinstance(payload, dict):
            for language in payload:
                if language and language not in available and language != "live_chat":
                    available.append(language)
    preferred = [language for language in available if language.endswith("-orig")]
    source_language = str(info.get("language") or "").strip()
    if source_language in available and source_language not in preferred:
        preferred.append(source_language)
    for fallback in ("en-orig", "en"):
        if fallback in available and fallback not in preferred:
            preferred.append(fallback)
    return preferred[:3]


def output_dir(channel_id, video_id):
    return DOWNLOAD_ROOT / channel_id / video_id


def find_downloaded_media(directory, video_id):
    candidates = [
        path
        for path in directory.glob(f"{video_id}.*")
        if path.is_file() and path.suffix.lower() in VIDEO_EXTS
    ]
    candidates.sort(key=lambda path: path.stat().st_size, reverse=True)
    return candidates[0] if candidates else None


def find_artifact(directory, *, extensions, excluded_names=()):
    excluded = {str(name).lower() for name in excluded_names}
    candidates = [
        path
        for path in directory.rglob("*")
        if path.is_file()
        and path.suffix.lower() in extensions
        and path.name.lower() not in excluded
        and "postprocess" not in {part.lower() for part in path.parts}
    ]
    candidates.sort(key=lambda path: path.stat().st_size, reverse=True)
    return candidates[0] if candidates else None


def download_video(info, retries):
    video_id = str(info["id"])
    directory = output_dir(str(info["channel_id"]), video_id)
    directory.mkdir(parents=True, exist_ok=True)
    existing_media = find_downloaded_media(directory, video_id)
    if existing_media:
        return existing_media, "", "Reused existing local YouTube media."
    subtitle_languages = preferred_subtitle_languages(info)
    args = [
        *ytdlp_base_args(),
        "--no-playlist",
        "--no-write-comments",
        "-f",
        "bv*[height<=1080]+ba/b[height<=1080]",
        "--merge-output-format",
        "mp4",
        "--write-info-json",
        "--write-thumbnail",
        "--write-subs",
        "--write-auto-subs",
        "--sub-format",
        "vtt",
        "--download-archive",
        str(ARCHIVE_PATH),
        "-o",
        str(directory / f"{video_id}.%(ext)s"),
        "-o",
        f"subtitle:{directory / 'subtitles' / (video_id + '.%(language)s.%(ext)s')}",
        str(info.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}"),
    ]
    if subtitle_languages:
        args[args.index("--sub-format") : args.index("--sub-format")] = [
            "--sub-langs",
            ",".join(subtitle_languages),
        ]
    last_error = ""
    for attempt in range(retries + 1):
        result = base.run_command(args, timeout=60 * 60 * 3, check=False)
        if result.returncode == 0:
            media_path = find_downloaded_media(directory, video_id)
            if media_path:
                return media_path, result.stderr, ""
            last_error = f"yt-dlp succeeded but no media file was found in {directory}"
        else:
            last_error = (result.stderr or result.stdout)[-3000:]
        if attempt < retries:
            time.sleep(3)
    raise RuntimeError(last_error)


def write_local_artifacts(info, media_path=None):
    video_id = str(info["id"])
    channel_id = str(info.get("channel_id") or "")
    directory = output_dir(channel_id, video_id)
    directory.mkdir(parents=True, exist_ok=True)
    description_path = directory / f"{video_id}.description.txt"
    description_path.write_text(str(info.get("description") or ""), encoding="utf-8")
    subtitle_paths = sorted(
        path
        for path in directory.joinpath("subtitles").glob("*")
        if path.is_file() and path.suffix.lower() in SUBTITLE_EXTS
    ) if directory.joinpath("subtitles").exists() else []
    info_json_path = directory / f"{video_id}.info.json"
    cover_path = find_artifact(
        directory,
        extensions=IMAGE_EXTS,
        excluded_names={path.name for path in subtitle_paths},
    )
    metrics = metrics_from_info(info)
    metrics_path = directory / "metrics.json"
    metrics_path.write_text(
        json.dumps(
            {
                "captured_at": base.now_str(),
                "platform": ps.PLATFORM_YOUTUBE,
                "platform_video_id": video_id,
                "source": "youtube-ytdlp",
                "metrics": metrics,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    metadata_path = directory / "metadata.json"
    metadata = {
        "platform": ps.PLATFORM_YOUTUBE,
        "id": video_id,
        "title": info.get("title"),
        "channel": info.get("channel"),
        "channel_id": channel_id,
        "uploader_id": info.get("uploader_id"),
        "webpage_url": info.get("webpage_url"),
        "published_at": published_at(info),
        "timestamp": info.get("timestamp"),
        "upload_date": info.get("upload_date"),
        "duration": info.get("duration"),
        "language": info.get("language"),
        "thumbnail": info.get("thumbnail"),
        "description": info.get("description"),
        "subtitle_languages": preferred_subtitle_languages(info),
        "metrics": metrics,
        "media_files": [{"path": str(media_path)}] if media_path else [],
        "files": {
            "video_path": str(media_path) if media_path else None,
            "info_json_path": str(info_json_path) if info_json_path.exists() else None,
            "description_path": str(description_path),
            "cover_path": str(cover_path) if cover_path else None,
            "subtitle_paths": [str(path) for path in subtitle_paths],
            "metrics_path": str(metrics_path),
        },
    }
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "metadata_path": metadata_path,
        "description_path": description_path,
        "cover_path": cover_path,
        "subtitle_paths": subtitle_paths,
        "metrics": metrics,
        "metrics_path": metrics_path,
    }


def ensure_platform_options(config, dry_run=False):
    for table_key in ("creators", "videos", "video_metric_snapshots"):
        table = config["tables"].get(table_key)
        if not table:
            continue
        table_id = table["table_id"]
        fields = base.field_names(config, table_id)
        if "平台" not in fields:
            continue
        creator_add.ensure_platform_option(
            config,
            table_id,
            fields,
            ps.PLATFORM_YOUTUBE,
            dry_run=dry_run,
        )
    content_table = config["tables"].get("content_works")
    if content_table:
        table_id = content_table["table_id"]
        fields = base.field_names(config, table_id)
        if "主下载平台" in fields:
            creator_add.ensure_select_option(
                config,
                table_id,
                fields,
                "主下载平台",
                ps.PLATFORM_YOUTUBE,
                dry_run=dry_run,
            )


def row_for_video(info, creator, artifacts, media_path, metrics_only):
    return [
        str(info.get("title") or info["id"]),
        ps.PLATFORM_YOUTUBE,
        str(info["id"]),
        None,
        str(info.get("webpage_url") or f"https://www.youtube.com/watch?v={info['id']}"),
        [{"id": creator["record_id"]}],
        published_at(info),
        int(info["duration"]) if isinstance(info.get("duration"), (int, float)) else None,
        str(media_path) if media_path else None,
        str(artifacts["metadata_path"]),
        str(artifacts["description_path"]),
        str(artifacts["cover_path"]) if artifacts.get("cover_path") else None,
        None,
        "跳过",
        0,
        "跳过" if metrics_only else "已下载",
        "未下载",
        "未转写",
        base.now_str(),
    ]


def parse_args():
    parser = argparse.ArgumentParser(
        description="Download the latest long-form videos from tracked YouTube creators."
    )
    parser.add_argument("--videos-per-creator", type=int, default=3)
    parser.add_argument("--max-creators", type=int)
    parser.add_argument("--max-total-videos", type=int)
    parser.add_argument("--recent-days", type=int, default=7)
    parser.add_argument("--published-date", help="Window end date in YYYY-MM-DD. Defaults to today.")
    parser.add_argument("--retries", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    if args.videos_per_creator < 1:
        raise ValueError("--videos-per-creator must be >= 1")
    if args.recent_days < 1:
        raise ValueError("--recent-days must be >= 1")
    ensure_dirs()
    config = base.load_config()
    started_at = base.now_str()
    started_perf = time.perf_counter()
    end_date = (
        base.parse_iso_date(args.published_date, option_name="--published-date")
        if args.published_date
        else datetime.now().date()
    )
    start_date = end_date - timedelta(days=args.recent_days - 1)
    manifest_path = MANIFEST_ROOT / f"{base.ts_slug()}-youtube-latest-download.json"
    manifest = {
        "started_at": started_at,
        "platform": ps.PLATFORM_YOUTUBE,
        "videos_per_creator": args.videos_per_creator,
        "recent_days": args.recent_days,
        "date_window_start": str(start_date),
        "date_window_end": str(end_date),
        "dry_run": args.dry_run,
        "creators": [],
        "successes": [],
        "downloaded": [],
        "metrics_only": [],
        "would_download": [],
        "skipped_existing": [],
        "skipped_not_recent": [],
        "failures": [],
        "created_record_ids": [],
        "created_snapshot_record_ids": [],
        "manifest_path": str(manifest_path),
    }
    base.write_manifest(manifest_path, manifest)

    try:
        manifest["dependencies"] = precheck_dependencies()
    except Exception as exc:
        manifest["failures"].append(
            {"stage": "dependency_precheck", "error": str(exc)[-3000:]}
        )
        manifest["ended_at"] = base.now_str()
        manifest["summary"] = {
            "creators": 0,
            "downloaded": 0,
            "metrics_only": 0,
            "would_download": 0,
            "skipped_existing": 0,
            "skipped_not_recent": 0,
            "failed": 1,
            "created_video_records": 0,
            "created_metric_snapshots": 0,
        }
        manifest["timings"] = {"total_seconds": round(time.perf_counter() - started_perf, 3)}
        base.write_manifest(manifest_path, manifest)
        print(json.dumps(manifest["summary"], ensure_ascii=False, indent=2))
        print(f"Manifest: {manifest_path}")
        return 1

    ensure_platform_options(config, dry_run=args.dry_run)
    creators = load_creators(config, args.max_creators)
    existing = existing_video_ids(config)
    manifest["creator_count"] = len(creators)
    rows_to_create = []
    pending_writes = []
    total_seen = 0

    for creator in creators:
        print(f"[youtube creator] {creator['name']} ({creator['channel_id']})")
        creator_result = {
            "name": creator["name"],
            "channel_id": creator["channel_id"],
            "videos": [],
        }
        manifest["creators"].append(creator_result)
        try:
            entries, warnings = list_latest_entries(creator, args.videos_per_creator)
            if warnings.strip():
                creator_result["list_warnings"] = warnings.strip()[-1500:]
        except Exception as exc:
            failure = {
                "creator": creator["name"],
                "channel_id": creator["channel_id"],
                "stage": "list",
                "error": str(exc)[-3000:],
            }
            manifest["failures"].append(failure)
            base.write_manifest(manifest_path, manifest)
            print(f"  list failed: {exc}")
            continue

        for entry in entries:
            if args.max_total_videos is not None and total_seen >= args.max_total_videos:
                break
            total_seen += 1
            video_id = entry["platform_video_id"]
            item = dict(entry)
            creator_result["videos"].append(item)
            if video_id in existing:
                item["status"] = "skipped_existing"
                manifest["skipped_existing"].append(
                    {"creator": creator["name"], "platform_video_id": video_id}
                )
                base.write_manifest(manifest_path, manifest)
                print(f"  {video_id}: skipped existing")
                continue
            try:
                info, warnings = fetch_video_info(entry["url"])
                if str(info.get("channel_id") or "") != creator["channel_id"]:
                    raise RuntimeError(
                        f"video owner mismatch for {video_id}: {info.get('channel_id')}"
                    )
                published = published_at(info)
                if not published or not base.publish_date_in_window(published, start_date, end_date):
                    skipped = {
                        "creator": creator["name"],
                        "channel_id": creator["channel_id"],
                        "platform_video_id": video_id,
                        "published": published,
                    }
                    item.update(skipped)
                    item["status"] = "skipped_not_recent"
                    manifest["skipped_not_recent"].append(skipped)
                    base.write_manifest(manifest_path, manifest)
                    print(f"  {video_id}: skipped published={published or 'unknown'}")
                    continue
                metrics_only = (
                    creator["collection_strategy"] == cross_model.CREATOR_STRATEGY_METRICS_ONLY
                )
                if args.dry_run:
                    would = {
                        "creator": creator["name"],
                        "channel_id": creator["channel_id"],
                        "platform_video_id": video_id,
                        "title": info.get("title"),
                        "published": published,
                        "metrics_only": metrics_only,
                        "subtitle_languages": preferred_subtitle_languages(info),
                    }
                    item.update(would)
                    item["status"] = "would_create_metrics_only" if metrics_only else "would_download"
                    manifest["would_download"].append(would)
                    base.write_manifest(manifest_path, manifest)
                    print(f"  {video_id}: {item['status']}")
                    continue

                media_path = None
                download_warnings = warnings
                reuse_note = ""
                if not metrics_only:
                    media_path, download_warnings, reuse_note = download_video(info, args.retries)
                artifacts = write_local_artifacts(info, media_path=media_path)
                success = {
                    "creator": creator["name"],
                    "channel_id": creator["channel_id"],
                    "platform_video_id": video_id,
                    "title": info.get("title"),
                    "published": published,
                    "duration": info.get("duration"),
                    "video_path": str(media_path) if media_path else None,
                    "metadata_path": str(artifacts["metadata_path"]),
                    "description_path": str(artifacts["description_path"]),
                    "cover_path": str(artifacts["cover_path"]) if artifacts.get("cover_path") else None,
                    "subtitle_paths": [str(path) for path in artifacts["subtitle_paths"]],
                    "metrics_path": str(artifacts["metrics_path"]),
                    "metrics_only": metrics_only,
                    "status": "metrics_only" if metrics_only else "downloaded",
                }
                if download_warnings.strip():
                    success["warnings"] = download_warnings.strip()[-1500:]
                if reuse_note:
                    success["note"] = reuse_note
                manifest["successes"].append(success)
                manifest["metrics_only" if metrics_only else "downloaded"].append(success)
                rows_to_create.append(
                    row_for_video(info, creator, artifacts, media_path, metrics_only)
                )
                pending_writes.append(
                    {
                        "success": success,
                        "platform_video_id": video_id,
                        "metrics": artifacts["metrics"],
                        "metrics_path": artifacts["metrics_path"],
                        "video_title": info.get("title"),
                    }
                )
                existing.add(video_id)
                item.update(success)
                base.write_manifest(manifest_path, manifest)
                print(f"  {video_id}: {success['status']}")
            except Exception as exc:
                failure = {
                    "creator": creator["name"],
                    "channel_id": creator["channel_id"],
                    "platform_video_id": video_id,
                    "stage": "ingest",
                    "error": str(exc)[-3000:],
                }
                manifest["failures"].append(failure)
                item["status"] = "failed"
                item["error"] = failure["error"]
                base.write_manifest(manifest_path, manifest)
                print(f"  {video_id}: failed: {exc}")
        if args.max_total_videos is not None and total_seen >= args.max_total_videos:
            break

    created_ids = [] if args.dry_run else base.batch_create_video_records(config, rows_to_create)
    manifest["created_record_ids"] = created_ids
    if len(created_ids) != len(pending_writes):
        if not args.dry_run:
            manifest["failures"].append(
                {
                    "stage": "video_record_write",
                    "error": (
                        f"created {len(created_ids)} video records for "
                        f"{len(pending_writes)} pending rows"
                    ),
                }
            )
    snapshot_items = []
    for pending, record_id in zip(pending_writes, created_ids):
        pending["success"]["record_id"] = record_id
        if pending["metrics"]:
            snapshot_items.append(
                {
                    "video_record_id": record_id,
                    "platform_video_id": pending["platform_video_id"],
                    "metrics": pending["metrics"],
                    "metrics_path": pending["metrics_path"],
                    "snapshot_time": base.now_str(),
                    "data_source": "youtube-ytdlp",
                    "video_title": pending.get("video_title"),
                }
            )
    if snapshot_items:
        try:
            manifest["created_snapshot_record_ids"] = base.batch_create_metric_snapshots(
                config,
                snapshot_items,
                platform=ps.PLATFORM_YOUTUBE,
                default_data_source="youtube-ytdlp",
            )
        except Exception as exc:
            manifest["failures"].append(
                {"stage": "metric_snapshot_write", "error": str(exc)[-3000:]}
            )

    manifest["ended_at"] = base.now_str()
    manifest["summary"] = {
        "creators": len(creators),
        "downloaded": len(manifest["downloaded"]),
        "metrics_only": len(manifest["metrics_only"]),
        "would_download": len(manifest["would_download"]),
        "skipped_existing": len(manifest["skipped_existing"]),
        "skipped_not_recent": len(manifest["skipped_not_recent"]),
        "failed": len(manifest["failures"]),
        "created_video_records": len(created_ids),
        "created_metric_snapshots": len(manifest["created_snapshot_record_ids"]),
    }
    manifest["timings"] = {"total_seconds": round(time.perf_counter() - started_perf, 3)}
    base.write_manifest(manifest_path, manifest)
    if not args.dry_run:
        failures_summary = "; ".join(
            f"{item.get('creator')} {item.get('platform_video_id', '')}: {item.get('stage')}"
            for item in manifest["failures"][:10]
        )
        base.create_task_log(
            config,
            started_at,
            manifest["ended_at"],
            len(manifest["successes"]),
            len(manifest["failures"]),
            manifest_path,
            failures_summary,
            task_name="下载 YouTube 博主最新长视频",
            task_type="视频列表采集",
            target_scope=f"飞书博主表：持续跟踪的 YouTube 博主，最近 {args.recent_days} 天",
        )
    print(json.dumps(manifest["summary"], ensure_ascii=False, indent=2))
    print(f"Manifest: {manifest_path}")
    return 1 if manifest["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
