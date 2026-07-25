from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import cross_platform_model as model
import download_bili_following_latest as bili
import platform_metric_collectors as collectors
import platform_schema as ps
from feishu_helpers import create_records, update_record, write_json_atomic


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"

BASE_SNAPSHOT_FIELDS = [
    "关联视频",
    "快照时间",
    "播放量",
    "点赞量",
    "投币数",
    "收藏数",
    "分享数",
    "评论数",
    "弹幕数",
    "粉丝数快照",
    "备注",
]


def now_str(value: datetime | None = None) -> str:
    return (value or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def ts_slug(value: datetime | None = None) -> str:
    return (value or datetime.now()).strftime("%Y%m%d-%H%M%S")


def require_schema(config: dict[str, Any]) -> tuple[str, str, str]:
    tables = config.get("tables") or {}
    videos_table = (tables.get("videos") or {}).get("table_id")
    snapshots_table = (tables.get("video_metric_snapshots") or {}).get("table_id")
    creators_table = (tables.get("creators") or {}).get("table_id")
    if not all([videos_table, snapshots_table, creators_table]):
        raise RuntimeError("Feishu config is missing videos, video_metric_snapshots, or creators table IDs")
    snapshot_fields = bili.field_names(config, snapshots_table)
    required = set(BASE_SNAPSHOT_FIELDS) | {
        model.CHECKPOINT_FIELD,
        model.SNAPSHOT_KEY_FIELD,
        model.TARGET_SNAPSHOT_TIME_FIELD,
        model.PUBLISH_AGE_HOURS_FIELD,
        model.CAPTURE_LAG_MINUTES_FIELD,
        "平台",
        model.DATA_SOURCE_FIELD,
        "视频标题",
        model.CONTENT_WORK_LINK_FIELD,
    }
    missing = sorted(required - set(snapshot_fields))
    if missing:
        raise RuntimeError(
            "Metric checkpoint fields are missing: " + ", ".join(missing) + ". Run the migration first."
        )
    return videos_table, snapshots_table, creators_table


def load_videos(config: dict[str, Any], table_id: str) -> list[dict[str, Any]]:
    available = bili.field_names(config, table_id)
    desired = [
        "视频标题",
        "平台",
        "平台视频ID",
        "视频链接",
        "关联博主",
        "发布时间",
        "最近采集时间",
        model.CONTENT_WORK_LINK_FIELD,
        model.DOWNLOAD_STRATEGY_FIELD,
    ]
    fields = [field for field in desired if field in available]
    rows = bili.list_records(config, table_id, fields)
    for row in rows:
        for field in desired:
            row.setdefault(field, None)
    return rows


def load_creators(config: dict[str, Any], table_id: str) -> dict[str, dict[str, Any]]:
    available = bili.field_names(config, table_id)
    desired = [
        "博主名称",
        "平台",
        "平台用户ID",
        "主页链接",
        model.CREATOR_COLLECTION_STRATEGY_FIELD,
    ]
    rows = bili.list_records(config, table_id, [field for field in desired if field in available])
    return {row["_record_id"]: row for row in rows}


def load_existing_snapshot_keys(config: dict[str, Any], table_id: str) -> set[str]:
    available = bili.field_names(config, table_id)
    desired = [
        model.SNAPSHOT_KEY_FIELD,
        model.CHECKPOINT_FIELD,
        "关联视频",
        "快照时间",
    ]
    rows = bili.list_records(config, table_id, [field for field in desired if field in available])
    keys: set[str] = set()
    for row in rows:
        key = model.cell_text(row.get(model.SNAPSHOT_KEY_FIELD))
        if key:
            keys.add(key)
            continue
        checkpoint = model.cell_text(row.get(model.CHECKPOINT_FIELD))
        if checkpoint in model.CHECKPOINT_DAYS:
            for video_record_id in model.link_ids(row.get("关联视频")):
                keys.add(model.snapshot_unique_key(video_record_id, checkpoint))
    return keys


def configured_enabled_from(config: dict[str, Any], override: str | None) -> datetime:
    raw = override or (config.get("metric_checkpoints") or {}).get("enabled_from")
    if not raw:
        raise RuntimeError(
            "metric_checkpoints.enabled_from is missing. Run migrate_cross_platform_metrics.py or pass --enabled-from."
        )
    parsed = model.parse_datetime(raw)
    if not parsed:
        raise RuntimeError(f"Invalid metric checkpoint enabled_from: {raw!r}")
    return parsed


def build_scheduled_candidates(
    videos: list[dict[str, Any]],
    existing_keys: set[str],
    *,
    checkpoints: list[str],
    now: datetime,
    enabled_from: datetime,
    max_lag_hours: float,
    platforms: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    candidates: list[dict[str, Any]] = []
    ignored = {"missing_publish_time": 0, "future": 0, "pre_feature": 0, "overdue": 0, "existing": 0}
    for video in videos:
        platform = ps.video_platform(video)
        if platform not in ps.PLATFORMS or (platforms and platform not in platforms):
            continue
        published_at = model.parse_datetime(video.get("发布时间"))
        if not published_at:
            ignored["missing_publish_time"] += 1
            continue
        for checkpoint in checkpoints:
            target = model.checkpoint_target(published_at, checkpoint)
            key = model.snapshot_unique_key(video["_record_id"], checkpoint)
            if key in existing_keys:
                ignored["existing"] += 1
                continue
            if target < enabled_from:
                ignored["pre_feature"] += 1
                continue
            if now < target:
                ignored["future"] += 1
                continue
            if now > target + timedelta(hours=max_lag_hours):
                ignored["overdue"] += 1
                continue
            candidates.append(
                {
                    "video": video,
                    "checkpoint": checkpoint,
                    "target_at": target,
                    "snapshot_key": key,
                }
            )
    candidates.sort(key=lambda item: (item["target_at"], item["video"]["_record_id"], item["checkpoint"]))
    return candidates, ignored


def build_live_candidates(
    videos: list[dict[str, Any]],
    existing_keys: set[str],
    *,
    now: datetime,
    video_record_ids: set[str],
    work_record_id: str | None,
    platforms: set[str] | None = None,
) -> list[dict[str, Any]]:
    if not video_record_ids and not work_record_id:
        raise RuntimeError("--live requires --video-record-id or --work-record-id; refusing to refresh every video")
    candidates = []
    for video in videos:
        platform = ps.video_platform(video)
        if platform not in ps.PLATFORMS or (platforms and platform not in platforms):
            continue
        selected = video["_record_id"] in video_record_ids
        if work_record_id and work_record_id in model.link_ids(video.get(model.CONTENT_WORK_LINK_FIELD)):
            selected = True
        if not selected:
            continue
        key = model.snapshot_unique_key(video["_record_id"], model.CHECKPOINT_LIVE, captured_at=now)
        if key in existing_keys:
            continue
        candidates.append(
            {
                "video": video,
                "checkpoint": model.CHECKPOINT_LIVE,
                "target_at": now,
                "snapshot_key": key,
            }
        )
    return candidates


def creator_for_video(video: dict[str, Any], creators: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    linked = [creators[item] for item in model.link_ids(video.get("关联博主")) if item in creators]
    platform = ps.video_platform(video)
    return next((item for item in linked if ps.has_platform(item.get("平台"), platform)), linked[0] if linked else None)


def snapshot_row(
    candidate: dict[str, Any],
    result: dict[str, Any],
    *,
    captured_at: datetime,
) -> tuple[list[str], list[Any]]:
    video = candidate["video"]
    published_at = model.parse_datetime(video.get("发布时间"))
    target_at = candidate["target_at"]
    metrics = result.get("metrics") or {}
    publish_age_hours = (
        round((captured_at - published_at).total_seconds() / 3600, 2) if published_at else None
    )
    lag_minutes = round((captured_at - target_at).total_seconds() / 60)
    values: dict[str, Any] = {
        "关联视频": [{"id": video["_record_id"]}],
        "快照时间": now_str(captured_at),
        "播放量": metrics.get("播放量"),
        "点赞量": metrics.get("点赞量"),
        "投币数": metrics.get("投币数"),
        "收藏数": metrics.get("收藏数"),
        "分享数": metrics.get("分享数"),
        "评论数": metrics.get("评论数"),
        "弹幕数": metrics.get("弹幕数"),
        "粉丝数快照": metrics.get("粉丝数快照"),
        "备注": (
            f"checkpoint={candidate['checkpoint']}; platform_video_id={result.get('platform_video_id') or ''}; "
            f"target_at={now_str(target_at)}; source={result.get('source') or ''}"
        ),
        model.CHECKPOINT_FIELD: candidate["checkpoint"],
        model.SNAPSHOT_KEY_FIELD: candidate["snapshot_key"],
        model.TARGET_SNAPSHOT_TIME_FIELD: now_str(target_at),
        model.PUBLISH_AGE_HOURS_FIELD: publish_age_hours,
        model.CAPTURE_LAG_MINUTES_FIELD: lag_minutes,
        "平台": ps.video_platform(video),
        model.DATA_SOURCE_FIELD: result.get("source"),
        "视频标题": model.cell_text(video.get("视频标题")),
        model.CONTENT_WORK_LINK_FIELD: [
            {"id": item} for item in model.link_ids(video.get(model.CONTENT_WORK_LINK_FIELD))
        ],
    }
    fields = list(values)
    return fields, [values[field] for field in fields]


def run(args: argparse.Namespace) -> tuple[Path, dict[str, Any]]:
    started_at = datetime.now()
    now = model.parse_datetime(args.now) if args.now else started_at
    if not now:
        raise RuntimeError(f"Invalid --now value: {args.now!r}")
    config = bili.load_config()
    videos_table, snapshots_table, creators_table = require_schema(config)
    videos = load_videos(config, videos_table)
    creators = load_creators(config, creators_table)
    existing_keys = load_existing_snapshot_keys(config, snapshots_table)
    platforms = set(args.platform or []) or None

    ignored: dict[str, int] = {}
    if args.live:
        candidates = build_live_candidates(
            videos,
            existing_keys,
            now=now,
            video_record_ids=set(args.video_record_id or []),
            work_record_id=args.work_record_id,
            platforms=platforms,
        )
    else:
        checkpoints = args.checkpoint or [model.CHECKPOINT_T3, model.CHECKPOINT_T7]
        enabled_from = configured_enabled_from(config, args.enabled_from)
        configured_lag = (config.get("metric_checkpoints") or {}).get("max_lag_hours")
        max_lag_hours = (
            args.max_lag_hours
            if args.max_lag_hours is not None
            else float(configured_lag or model.DEFAULT_CHECKPOINT_MAX_LAG_HOURS)
        )
        candidates, ignored = build_scheduled_candidates(
            videos,
            existing_keys,
            checkpoints=checkpoints,
            now=now,
            enabled_from=enabled_from,
            max_lag_hours=max_lag_hours,
            platforms=platforms,
        )
    if args.limit is not None:
        candidates = candidates[: args.limit]

    manifest: dict[str, Any] = {
        "started_at": now_str(started_at),
        "logical_now": now_str(now),
        "mode": "live" if args.live else "scheduled",
        "dry_run": args.dry_run,
        "candidate_count": len(candidates),
        "ignored": ignored,
        "planned": [],
        "successes": [],
        "failures": [],
        "deferred": [],
        "created_snapshot_record_ids": [],
    }
    manifest_path = (
        Path(args.manifest_output)
        if args.manifest_output
        else MANIFEST_ROOT / f"{ts_slug()}-metric-checkpoints.json"
    )
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path

    if args.dry_run:
        for candidate in candidates:
            video = candidate["video"]
            manifest["planned"].append(
                {
                    "video_record_id": video["_record_id"],
                    "platform": ps.video_platform(video),
                    "platform_video_id": model.cell_text(video.get("平台视频ID")),
                    "checkpoint": candidate["checkpoint"],
                    "target_at": now_str(candidate["target_at"]),
                    "snapshot_key": candidate["snapshot_key"],
                }
            )
        manifest["ended_at"] = now_str()
        manifest["summary"] = {"planned": len(manifest["planned"]), "successes": 0, "failures": 0, "deferred": 0}
        write_json_atomic(manifest_path, manifest)
        return manifest_path, manifest

    stopped_platforms: set[str] = set()
    xhs_attempts = 0
    for candidate in candidates:
        video = candidate["video"]
        platform = ps.video_platform(video)
        item = {
            "video_record_id": video["_record_id"],
            "platform": platform,
            "platform_video_id": model.cell_text(video.get("平台视频ID")),
            "checkpoint": candidate["checkpoint"],
            "target_at": now_str(candidate["target_at"]),
            "snapshot_key": candidate["snapshot_key"],
        }
        if platform in stopped_platforms:
            manifest["deferred"].append({**item, "reason": "platform_stopped_after_risk_signal"})
            continue
        if platform == ps.PLATFORM_XIAOHONGSHU and xhs_attempts >= args.max_xhs_per_run:
            manifest["deferred"].append({**item, "reason": "max_xhs_per_run"})
            continue
        try:
            if platform == ps.PLATFORM_XIAOHONGSHU:
                xhs_attempts += 1
            result = collectors.collect(video, creator_for_video(video, creators))
            captured_at = datetime.now()
            fields, row = snapshot_row(candidate, result, captured_at=captured_at)
            created_ids = create_records(config, snapshots_table, fields, [row])
            snapshot_record_id = created_ids[0]
            update_record(config, videos_table, video["_record_id"], {"最近采集时间": now_str(captured_at)})
            manifest["created_snapshot_record_ids"].append(snapshot_record_id)
            manifest["successes"].append(
                {
                    **item,
                    "snapshot_record_id": snapshot_record_id,
                    "captured_at": now_str(captured_at),
                    "source": result.get("source"),
                    "metrics": result.get("metrics"),
                }
            )
            existing_keys.add(candidate["snapshot_key"])
        except collectors.StopPlatformCollection as exc:
            stopped_platforms.add(platform)
            manifest["failures"].append({**item, "error": collectors.redact_secrets(exc), "stop_platform": True})
        except Exception as exc:
            manifest["failures"].append({**item, "error": collectors.redact_secrets(exc)})
        write_json_atomic(manifest_path, manifest)
        if args.request_delay_seconds > 0:
            time.sleep(args.request_delay_seconds)

    manifest["ended_at"] = now_str()
    manifest["summary"] = {
        "planned": len(candidates),
        "successes": len(manifest["successes"]),
        "failures": len(manifest["failures"]),
        "deferred": len(manifest["deferred"]),
    }
    write_json_atomic(manifest_path, manifest)

    if not args.no_task_log:
        failure_summary = "; ".join(
            f"{item.get('platform')}/{item.get('platform_video_id')}: {item.get('error')}"
            for item in manifest["failures"][:8]
        )
        if manifest["deferred"]:
            deferred_summary = "; ".join(
                f"{item.get('platform')}/{item.get('platform_video_id')}: {item.get('reason')}"
                for item in manifest["deferred"][:8]
            )
            failure_summary = "; ".join(part for part in [failure_summary, deferred_summary] if part)
        bili.create_task_log(
            config,
            now_str(started_at),
            manifest["ended_at"],
            len(manifest["successes"]),
            len(manifest["failures"]) + len(manifest["deferred"]),
            manifest_path,
            failure_summary,
            task_name="跨平台视频指标检查点",
            task_type="指标快照",
            target_scope=("指定内容作品即时刷新" if args.live else "按各平台发布时间执行 T+3/T+7"),
        )
    return manifest_path, manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Append T+3/T+7 or live metric snapshots without downloading media.")
    parser.add_argument("--checkpoint", action="append", choices=[model.CHECKPOINT_T3, model.CHECKPOINT_T7])
    parser.add_argument("--live", action="store_true", help="Collect an on-demand current snapshot.")
    parser.add_argument("--video-record-id", action="append")
    parser.add_argument("--work-record-id")
    parser.add_argument("--platform", action="append", choices=ps.PLATFORMS)
    parser.add_argument("--enabled-from")
    parser.add_argument("--max-lag-hours", type=float)
    parser.add_argument("--max-xhs-per-run", type=int, default=2)
    parser.add_argument("--request-delay-seconds", type=float, default=1.0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--now", help="Override logical current time for deterministic dry-run testing.")
    parser.add_argument("--manifest-output")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-task-log", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.max_xhs_per_run < 0:
        raise RuntimeError("--max-xhs-per-run must be >= 0")
    if args.request_delay_seconds < 0:
        raise RuntimeError("--request-delay-seconds must be >= 0")
    manifest_path, manifest = run(args)
    print(json.dumps({"manifest": str(manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
    if manifest["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
