from __future__ import annotations

import argparse
import json
from datetime import datetime
from typing import Any

import cross_platform_model as model
import download_bili_following_latest as bili
import platform_schema as ps


METRIC_FIELDS = ["播放量", "点赞量", "投币数", "收藏数", "分享数", "评论数", "弹幕数", "粉丝数快照"]


def resolve_work(config: dict[str, Any], record_id: str | None, title: str | None) -> dict[str, Any]:
    table = config["tables"][model.CONTENT_TABLE_CONFIG_KEY]["table_id"]
    fields = ["作品标题", "作品标识", "匹配状态", model.CONTENT_WORK_REVERSE_LINK_FIELD]
    works = bili.list_records(config, table, fields)
    if record_id:
        match = next((item for item in works if item["_record_id"] == record_id), None)
        if not match:
            raise RuntimeError(f"Content work record not found: {record_id}")
        return match
    target = model.normalize_title(title)
    if not target:
        raise RuntimeError("--title must contain searchable text")
    exact = [item for item in works if model.normalize_title(item.get("作品标题")) == target]
    matches = exact or [item for item in works if target in model.normalize_title(item.get("作品标题"))]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise RuntimeError(f"No content work matched title: {title}")
    candidates = ", ".join(
        f"{item['_record_id']}={model.cell_text(item.get('作品标题'))}" for item in matches[:10]
    )
    raise RuntimeError(f"Title matched multiple content works; use --work-record-id. Candidates: {candidates}")


def query(args: argparse.Namespace) -> dict[str, Any]:
    config = bili.load_config()
    if model.CONTENT_TABLE_CONFIG_KEY not in (config.get("tables") or {}):
        raise RuntimeError("content_works table is not configured; run the migration first")
    work = resolve_work(config, args.work_record_id, args.title)
    work_id = work["_record_id"]

    video_fields = [
        "视频标题",
        "平台",
        "平台视频ID",
        "视频链接",
        "发布时间",
        model.CONTENT_WORK_LINK_FIELD,
    ]
    videos = bili.list_records(config, config["tables"]["videos"]["table_id"], video_fields)
    publications = [
        item for item in videos if work_id in model.link_ids(item.get(model.CONTENT_WORK_LINK_FIELD))
    ]
    video_ids = {item["_record_id"] for item in publications}

    snapshot_fields = [
        "关联视频",
        "快照时间",
        model.CHECKPOINT_FIELD,
        model.TARGET_SNAPSHOT_TIME_FIELD,
        model.PUBLISH_AGE_HOURS_FIELD,
        model.CAPTURE_LAG_MINUTES_FIELD,
        "平台",
        model.DATA_SOURCE_FIELD,
        model.CONTENT_WORK_LINK_FIELD,
        *METRIC_FIELDS,
    ]
    snapshots = bili.list_records(
        config,
        config["tables"]["video_metric_snapshots"]["table_id"],
        snapshot_fields,
    )
    relevant = []
    for snapshot in snapshots:
        linked_videos = set(model.link_ids(snapshot.get("关联视频")))
        linked_works = set(model.link_ids(snapshot.get(model.CONTENT_WORK_LINK_FIELD)))
        if work_id in linked_works or linked_videos & video_ids:
            relevant.append(snapshot)

    checkpoints = args.checkpoint or [model.CHECKPOINT_T3, model.CHECKPOINT_T7]
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for snapshot in relevant:
        checkpoint = model.cell_text(snapshot.get(model.CHECKPOINT_FIELD))
        platform = ps.video_platform(snapshot)
        if checkpoint not in checkpoints or platform not in ps.PLATFORMS:
            continue
        key = (platform, checkpoint)
        captured_at = model.parse_datetime(snapshot.get("快照时间")) or datetime.min
        current = latest.get(key)
        current_time = model.parse_datetime((current or {}).get("快照时间")) or datetime.min
        if captured_at >= current_time:
            latest[key] = snapshot

    publication_by_platform = {ps.video_platform(item): item for item in publications if ps.video_platform(item)}
    rows = []
    missing = []
    for platform in ps.PLATFORMS:
        publication = publication_by_platform.get(platform)
        if not publication:
            missing.append({"platform": platform, "reason": "未关联平台发布"})
            continue
        for checkpoint in checkpoints:
            snapshot = latest.get((platform, checkpoint))
            if not snapshot:
                missing.append(
                    {
                        "platform": platform,
                        "checkpoint": checkpoint,
                        "video_record_id": publication["_record_id"],
                        "reason": "检查点快照尚未采集",
                    }
                )
                continue
            rows.append(
                {
                    "platform": platform,
                    "checkpoint": checkpoint,
                    "video_record_id": publication["_record_id"],
                    "platform_video_id": model.cell_text(publication.get("平台视频ID")),
                    "published_at": model.cell_text(publication.get("发布时间")),
                    "target_at": model.cell_text(snapshot.get(model.TARGET_SNAPSHOT_TIME_FIELD)),
                    "captured_at": model.cell_text(snapshot.get("快照时间")),
                    "publish_age_hours": snapshot.get(model.PUBLISH_AGE_HOURS_FIELD),
                    "capture_lag_minutes": snapshot.get(model.CAPTURE_LAG_MINUTES_FIELD),
                    "source": model.cell_text(snapshot.get(model.DATA_SOURCE_FIELD)),
                    "metrics": {field: snapshot.get(field) for field in METRIC_FIELDS if snapshot.get(field) is not None},
                }
            )
    return {
        "content_work": {
            "record_id": work_id,
            "title": model.cell_text(work.get("作品标题")),
            "work_key": model.cell_text(work.get("作品标识")),
            "match_status": model.cell_text(work.get("匹配状态")),
        },
        "publication_count": len(publications),
        "rows": rows,
        "missing": missing,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Show T+3/T+7 metrics for one cross-platform content work.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--work-record-id")
    group.add_argument("--title")
    parser.add_argument("--checkpoint", action="append", choices=[model.CHECKPOINT_T3, model.CHECKPOINT_T7])
    return parser.parse_args()


def main() -> None:
    print(json.dumps(query(parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
