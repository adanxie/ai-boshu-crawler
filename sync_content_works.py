from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import cross_platform_model as model
import download_bili_following_latest as bili
import platform_schema as ps
from feishu_helpers import (
    create_records,
    delete_records,
    update_record,
    update_records_same_patch,
    write_json_atomic,
)


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
CONTENT_TEXT_PATH_FIELDS = ["清洗文案路径", "视频文案路径", "原始文案路径"]
MAX_CONTENT_TEXT_BYTES = 2_000_000


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def require_schema(config: dict[str, Any]) -> tuple[str, str]:
    content = (config.get("tables") or {}).get(model.CONTENT_TABLE_CONFIG_KEY) or {}
    content_table_id = content.get("table_id")
    if not content_table_id:
        raise RuntimeError("Missing content_works table config. Run migrate_cross_platform_metrics.py first.")
    videos_table_id = config["tables"]["videos"]["table_id"]
    video_fields = bili.field_names(config, videos_table_id)
    required_video_fields = {
        model.CONTENT_WORK_LINK_FIELD,
        model.DOWNLOAD_STRATEGY_FIELD,
        model.MATCH_STATUS_FIELD,
        model.MATCH_NOTE_FIELD,
    }
    missing = sorted(required_video_fields - set(video_fields))
    if missing:
        raise RuntimeError(
            "Cross-platform video fields are missing: " + ", ".join(missing) + ". Run the migration first."
        )
    content_fields = bili.field_names(config, content_table_id)
    required_content_fields = {
        "作品标题",
        "作品标识",
        "匹配状态",
        "主下载平台",
        "主素材视频路径",
        "匹配依据",
        "首次发布时间",
        "最近关联时间",
        model.CONTENT_WORK_REVERSE_LINK_FIELD,
    }
    missing = sorted(required_content_fields - set(content_fields))
    if missing:
        raise RuntimeError("Content work fields are missing: " + ", ".join(missing))
    return videos_table_id, content_table_id


def load_creators(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    table_id = config["tables"]["creators"]["table_id"]
    available = bili.field_names(config, table_id)
    desired = [
        field
        for field in ["博主名称", "平台", model.CREATOR_IDENTITY_FIELD]
        if field in available
    ]
    return {row["_record_id"]: row for row in bili.list_records(config, table_id, desired)}


def load_videos(config: dict[str, Any], table_id: str) -> list[dict[str, Any]]:
    available = bili.field_names(config, table_id)
    desired = [
        "视频标题",
        "平台",
        "平台视频ID",
        "视频链接",
        "关联博主",
        "发布时间",
        "时长秒",
        "视频文件路径",
        *CONTENT_TEXT_PATH_FIELDS,
        model.CONTENT_WORK_LINK_FIELD,
        model.DOWNLOAD_STRATEGY_FIELD,
        model.MATCH_STATUS_FIELD,
        model.MATCH_NOTE_FIELD,
    ]
    fields = [field for field in desired if field in available]
    rows = bili.list_records(config, table_id, fields)
    for row in rows:
        for field in desired:
            row.setdefault(field, None)
    return rows


def safe_local_text(value: Any) -> str:
    raw = model.cell_text(value)
    if not raw:
        return ""
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(ROOT.resolve())
    except (FileNotFoundError, OSError, ValueError):
        return ""
    if not resolved.is_file() or resolved.stat().st_size > MAX_CONTENT_TEXT_BYTES:
        return ""
    return resolved.read_text(encoding="utf-8", errors="replace")


def add_content_text(videos: list[dict[str, Any]]) -> None:
    for video in videos:
        video["_content_text"] = ""
        for field in CONTENT_TEXT_PATH_FIELDS:
            text = safe_local_text(video.get(field))
            if text.strip():
                video["_content_text"] = text
                video["_content_text_source"] = field
                break


def load_works(config: dict[str, Any], table_id: str) -> list[dict[str, Any]]:
    fields = [
        "作品标题",
        "作品标识",
        "匹配状态",
        "主下载平台",
        "主素材视频路径",
        "匹配依据",
        "首次发布时间",
        "最近关联时间",
        model.CONTENT_WORK_REVERSE_LINK_FIELD,
    ]
    rows = bili.list_records(config, table_id, fields)
    for row in rows:
        for field in fields:
            row.setdefault(field, None)
    return rows


def add_creator_names(videos: list[dict[str, Any]], creators: dict[str, dict[str, Any]]) -> None:
    for video in videos:
        video["_creator_names"] = [
            creators[record_id].get("博主名称")
            for record_id in model.link_ids(video.get("关联博主"))
            if record_id in creators
        ]
        video["_creator_identity_keys"] = [
            creators[record_id].get(model.CREATOR_IDENTITY_FIELD)
            for record_id in model.link_ids(video.get("关联博主"))
            if record_id in creators and creators[record_id].get(model.CREATOR_IDENTITY_FIELD)
        ]


def linked_video_ids(work: dict[str, Any]) -> list[str]:
    return model.link_ids(work.get(model.CONTENT_WORK_REVERSE_LINK_FIELD))


def generated_singleton_work(
    video: dict[str, Any],
    works_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    work_ids = model.link_ids(video.get(model.CONTENT_WORK_LINK_FIELD))
    if len(work_ids) != 1:
        return None
    work = works_by_id.get(work_ids[0])
    if not work:
        return None
    if model.cell_text(work.get("匹配状态")) not in {"仅单平台", "待人工确认"}:
        return None
    if not model.cell_text(work.get("作品标识")).startswith("work_"):
        return None
    if linked_video_ids(work) != [video["_record_id"]]:
        return None
    return work


def candidate_sort_key(video: dict[str, Any]) -> tuple[int, int, datetime, str]:
    platform = ps.video_platform(video)
    is_linked_singleton = bool(model.link_ids(video.get(model.CONTENT_WORK_LINK_FIELD)))
    if is_linked_singleton:
        platform_order = {
            ps.PLATFORM_DOUYIN: 0,
            ps.PLATFORM_XIAOHONGSHU: 1,
            ps.PLATFORM_YOUTUBE: 2,
            ps.PLATFORM_BILI: 3,
        }
        phase = 1
    else:
        platform_order = {
            ps.PLATFORM_BILI: 0,
            ps.PLATFORM_YOUTUBE: 1,
            ps.PLATFORM_DOUYIN: 2,
            ps.PLATFORM_XIAOHONGSHU: 3,
        }
        phase = 0
    return (
        phase,
        platform_order.get(platform, 9),
        model.parse_datetime(video.get("发布时间")) or datetime.max,
        video["_record_id"],
    )


def best_work_match(
    video: dict[str, Any],
    works: list[dict[str, Any]],
    videos_by_id: dict[str, dict[str, Any]],
    *,
    exclude_work_id: str | None = None,
) -> tuple[dict[str, Any] | None, model.MatchEvidence | None, dict[str, Any] | None]:
    best_work = None
    best_evidence = None
    best_publication = None
    platform = ps.video_platform(video)
    for work in works:
        if work["_record_id"] == exclude_work_id:
            continue
        group_videos = [videos_by_id[item] for item in linked_video_ids(work) if item in videos_by_id]
        if any(ps.video_platform(item) == platform for item in group_videos):
            continue
        for existing in group_videos:
            evidence = model.publication_match(video, existing)
            if not evidence.eligible:
                continue
            if best_evidence is None or evidence.score > best_evidence.score:
                best_work = work
                best_evidence = evidence
                best_publication = existing
    return best_work, best_evidence, best_publication


def primary_publication(group: list[dict[str, Any]]) -> dict[str, Any]:
    bili_rows = [item for item in group if ps.video_platform(item) == ps.PLATFORM_BILI]
    for pool in (bili_rows, group):
        with_media = [item for item in pool if model.cell_text(item.get("视频文件路径"))]
        if with_media:
            return with_media[0]
    return bili_rows[0] if bili_rows else group[0]


def work_values(
    work: dict[str, Any],
    group: list[dict[str, Any]],
    *,
    match_status: str,
    match_note: str,
) -> dict[str, Any]:
    primary = primary_publication(group)
    publish_times = [model.parse_datetime(item.get("发布时间")) for item in group]
    publish_times = [item for item in publish_times if item]
    title = model.cell_text(primary.get("视频标题")) or model.cell_text(group[0].get("视频标题"))
    return {
        "作品标题": title,
        "作品标识": work.get("作品标识") or model.work_key_from_video(group[0]["_record_id"]),
        "匹配状态": match_status,
        "主下载平台": ps.video_platform(primary),
        "主素材视频路径": model.cell_text(primary.get("视频文件路径")),
        "匹配依据": match_note[:1000],
        "首次发布时间": model.format_datetime(min(publish_times)) if publish_times else None,
        "最近关联时间": now_str(),
    }


def create_work(
    config: dict[str, Any],
    content_table_id: str,
    video: dict[str, Any],
    *,
    status: str,
    note: str,
    dry_run: bool,
    dry_index: int,
) -> dict[str, Any]:
    work: dict[str, Any] = {"作品标识": model.work_key_from_video(video["_record_id"])}
    values = work_values(work, [video], match_status=status, match_note=note)
    fields = list(values)
    if dry_run:
        record_id = f"dry_work_{dry_index}"
    else:
        record_ids = create_records(config, content_table_id, fields, [[values[field] for field in fields]])
        record_id = record_ids[0]
    return {
        "_record_id": record_id,
        **values,
        model.CONTENT_WORK_REVERSE_LINK_FIELD: [],
    }


def publication_patch(
    video: dict[str, Any],
    work: dict[str, Any],
    *,
    status: str,
    note: str,
    group_has_bili: bool,
) -> dict[str, Any]:
    platform = ps.video_platform(video)
    patch: dict[str, Any] = {
        model.CONTENT_WORK_LINK_FIELD: [{"id": work["_record_id"]}],
        model.MATCH_STATUS_FIELD: status,
        model.MATCH_NOTE_FIELD: note[:1000],
    }
    if group_has_bili:
        patch[model.DOWNLOAD_STRATEGY_FIELD] = (
            model.DOWNLOAD_STRATEGY_PRIMARY
            if platform == ps.PLATFORM_BILI
            else model.DOWNLOAD_STRATEGY_METRICS_ONLY
        )
    return patch


def load_snapshot_links(config: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    table_id = config["tables"]["video_metric_snapshots"]["table_id"]
    available = bili.field_names(config, table_id)
    required = {"关联视频", model.CONTENT_WORK_LINK_FIELD}
    missing = sorted(required - set(available))
    if missing:
        raise RuntimeError("Snapshot link fields are missing: " + ", ".join(missing))
    return table_id, bili.list_records(config, table_id, sorted(required))


def snapshot_link_repairs(
    snapshots: list[dict[str, Any]],
    videos_by_id: dict[str, dict[str, Any]],
) -> dict[tuple[str, ...], list[str]]:
    repairs: dict[tuple[str, ...], list[str]] = {}
    for snapshot in snapshots:
        expected = sorted(
            {
                work_id
                for video_id in model.link_ids(snapshot.get("关联视频"))
                if video_id in videos_by_id
                for work_id in model.link_ids(videos_by_id[video_id].get(model.CONTENT_WORK_LINK_FIELD))
            }
        )
        actual = sorted(model.link_ids(snapshot.get(model.CONTENT_WORK_LINK_FIELD)))
        if expected != actual:
            repairs.setdefault(tuple(expected), []).append(snapshot["_record_id"])
    return repairs


def generated_empty_works(works: list[dict[str, Any]]) -> list[str]:
    return [
        work["_record_id"]
        for work in works
        if not linked_video_ids(work)
        and model.cell_text(work.get("作品标识")).startswith("work_")
        and model.cell_text(work.get("匹配状态")) in {"仅单平台", "待人工确认"}
    ]


def sync(args: argparse.Namespace) -> tuple[Path, dict[str, Any]]:
    started_at = now_str()
    config = bili.load_config()
    videos_table_id, content_table_id = require_schema(config)
    creators = load_creators(config)
    videos = load_videos(config, videos_table_id)
    add_creator_names(videos, creators)
    add_content_text(videos)
    videos_by_id = {item["_record_id"]: item for item in videos}
    works = load_works(config, content_table_id)
    works_by_id = {item["_record_id"]: item for item in works}

    selected_ids = set(args.video_record_id or [])
    cutoff = datetime.now() - timedelta(days=args.recent_days) if args.recent_days else None
    candidates = []
    for video in videos:
        work_ids = model.link_ids(video.get(model.CONTENT_WORK_LINK_FIELD))
        if work_ids and not generated_singleton_work(video, works_by_id):
            continue
        if selected_ids and video["_record_id"] not in selected_ids:
            continue
        published_at = model.parse_datetime(video.get("发布时间"))
        if cutoff and (not published_at or published_at < cutoff):
            continue
        candidates.append(video)
    candidates.sort(key=candidate_sort_key)
    if args.limit is not None:
        candidates = candidates[: args.limit]

    manifest: dict[str, Any] = {
        "started_at": started_at,
        "ended_at": None,
        "dry_run": args.dry_run,
        "recent_days": args.recent_days,
        "candidate_count": len(candidates),
        "created_works": [],
        "auto_linked": [],
        "reconciled_singletons": [],
        "unchanged_singletons": [],
        "single_platform": [],
        "pending_confirmation": [],
        "snapshot_link_repairs": [],
        "deleted_empty_works": [],
        "failures": [],
    }
    manifest_path = MANIFEST_ROOT / f"{ts_slug()}-content-work-sync.json"

    for index, video in enumerate(candidates, start=1):
        try:
            source_work = generated_singleton_work(video, works_by_id)
            if model.link_ids(video.get(model.CONTENT_WORK_LINK_FIELD)) and not source_work:
                continue
            work, evidence, matched_publication = best_work_match(
                video,
                works,
                videos_by_id,
                exclude_work_id=source_work["_record_id"] if source_work else None,
            )
            if work and evidence and evidence.auto_match:
                status = "自动匹配"
                note = f"自动关联到 {matched_publication['_record_id']}; {evidence.reason}"
                group = [videos_by_id[item] for item in linked_video_ids(work) if item in videos_by_id] + [video]
                manifest["auto_linked"].append(
                    {
                        "video_record_id": video["_record_id"],
                        "work_record_id": work["_record_id"],
                        "matched_video_record_id": matched_publication["_record_id"],
                        "evidence": evidence.to_dict(),
                    }
                )
                if source_work:
                    manifest["reconciled_singletons"].append(
                        {
                            "video_record_id": video["_record_id"],
                            "source_work_record_id": source_work["_record_id"],
                            "target_work_record_id": work["_record_id"],
                        }
                    )
            else:
                pending = bool(work and evidence and evidence.score >= args.pending_score)
                if source_work:
                    manifest["unchanged_singletons"].append(
                        {
                            "video_record_id": video["_record_id"],
                            "work_record_id": source_work["_record_id"],
                            "candidate_work_record_id": work["_record_id"] if work else None,
                            "candidate_evidence": evidence.to_dict() if evidence else None,
                        }
                    )
                    if pending:
                        manifest["pending_confirmation"].append(
                            {
                                "video_record_id": video["_record_id"],
                                "work_record_id": source_work["_record_id"],
                                "candidate_work_record_id": work["_record_id"],
                                "candidate_evidence": evidence.to_dict(),
                            }
                        )
                    continue
                status = "待人工确认" if pending else "仅单平台"
                if pending:
                    note = (
                        f"候选内容作品={work['_record_id']}; 候选平台发布={matched_publication['_record_id']}; "
                        f"未达到自动关联阈值; {evidence.reason}"
                    )
                else:
                    note = "未找到达到自动关联阈值的跨平台发布，先建立单平台内容作品。"
                work = create_work(
                    config,
                    content_table_id,
                    video,
                    status=status,
                    note=note,
                    dry_run=args.dry_run,
                    dry_index=index,
                )
                works.append(work)
                group = [video]
                manifest["created_works"].append(
                    {"work_record_id": work["_record_id"], "video_record_id": video["_record_id"], "status": status}
                )
                bucket = "pending_confirmation" if pending else "single_platform"
                manifest[bucket].append(
                    {
                        "video_record_id": video["_record_id"],
                        "work_record_id": work["_record_id"],
                        "candidate_evidence": evidence.to_dict() if evidence else None,
                    }
                )

            group_platforms = {ps.video_platform(item) for item in group}
            patch = publication_patch(
                video,
                work,
                status=status,
                note=note,
                group_has_bili=ps.PLATFORM_BILI in group_platforms,
            )
            if not args.dry_run:
                update_record(config, videos_table_id, video["_record_id"], patch)
            video.update(patch)
            if source_work:
                source_work[model.CONTENT_WORK_REVERSE_LINK_FIELD] = [
                    item
                    for item in source_work.get(model.CONTENT_WORK_REVERSE_LINK_FIELD) or []
                    if item.get("id") != video["_record_id"]
                ]
            reverse_links = work.setdefault(model.CONTENT_WORK_REVERSE_LINK_FIELD, [])
            if video["_record_id"] not in model.link_ids(reverse_links):
                reverse_links.append({"id": video["_record_id"]})

            effective_work_status = "自动匹配" if len(group_platforms) > 1 else status
            values = work_values(work, group, match_status=effective_work_status, match_note=note)
            if not args.dry_run:
                update_record(config, content_table_id, work["_record_id"], values)
            work.update(values)

            if ps.PLATFORM_BILI in group_platforms:
                for group_video in group:
                    strategy = (
                        model.DOWNLOAD_STRATEGY_PRIMARY
                        if ps.video_platform(group_video) == ps.PLATFORM_BILI
                        else model.DOWNLOAD_STRATEGY_METRICS_ONLY
                    )
                    if group_video.get(model.DOWNLOAD_STRATEGY_FIELD) == strategy:
                        continue
                    if not args.dry_run:
                        update_record(
                            config,
                            videos_table_id,
                            group_video["_record_id"],
                            {model.DOWNLOAD_STRATEGY_FIELD: strategy},
                        )
                    group_video[model.DOWNLOAD_STRATEGY_FIELD] = strategy
            write_json_atomic(manifest_path, manifest)
        except Exception as exc:
            manifest["failures"].append(
                {
                    "video_record_id": video.get("_record_id"),
                    "platform": ps.video_platform(video),
                    "platform_video_id": model.cell_text(video.get("平台视频ID")),
                    "error": str(exc)[-2000:],
                }
            )
            write_json_atomic(manifest_path, manifest)

    snapshot_table_id, snapshots = load_snapshot_links(config)
    repairs = snapshot_link_repairs(snapshots, videos_by_id)
    for work_ids, record_ids in repairs.items():
        patch = {model.CONTENT_WORK_LINK_FIELD: [{"id": item} for item in work_ids]}
        manifest["snapshot_link_repairs"].append(
            {"snapshot_record_ids": record_ids, "content_work_record_ids": list(work_ids)}
        )
        write_json_atomic(manifest_path, manifest)
        if not args.dry_run:
            try:
                update_records_same_patch(config, snapshot_table_id, record_ids, patch)
            except Exception as exc:
                manifest["failures"].append(
                    {
                        "stage": "snapshot_link_repair",
                        "snapshot_record_ids": record_ids,
                        "content_work_record_ids": list(work_ids),
                        "error": str(exc)[-2000:],
                    }
                )
                write_json_atomic(manifest_path, manifest)
                raise

    empty_work_ids = generated_empty_works(works)
    manifest["deleted_empty_works"] = empty_work_ids
    write_json_atomic(manifest_path, manifest)
    if not args.dry_run:
        try:
            delete_records(config, content_table_id, empty_work_ids)
        except Exception as exc:
            manifest["failures"].append(
                {
                    "stage": "empty_work_cleanup",
                    "content_work_record_ids": empty_work_ids,
                    "error": str(exc)[-2000:],
                }
            )
            write_json_atomic(manifest_path, manifest)
            raise

    manifest["ended_at"] = now_str()
    manifest["summary"] = {
        "created_works": len(manifest["created_works"]),
        "auto_linked": len(manifest["auto_linked"]),
        "reconciled_singletons": len(manifest["reconciled_singletons"]),
        "unchanged_singletons": len(manifest["unchanged_singletons"]),
        "single_platform": len(manifest["single_platform"]),
        "pending_confirmation": len(manifest["pending_confirmation"]),
        "snapshot_link_repairs": sum(
            len(item["snapshot_record_ids"]) for item in manifest["snapshot_link_repairs"]
        ),
        "deleted_empty_works": len(manifest["deleted_empty_works"]),
        "failures": len(manifest["failures"]),
    }
    write_json_atomic(manifest_path, manifest)

    if not args.dry_run:
        summary = "; ".join(
            f"{item.get('video_record_id')}: {item.get('error')}" for item in manifest["failures"][:8]
        )
        bili.create_task_log(
            config,
            started_at,
            manifest["ended_at"],
            len(manifest["created_works"]) + len(manifest["auto_linked"]),
            len(manifest["failures"]),
            manifest_path,
            summary,
            task_name="跨平台内容作品关联",
            task_type="视频列表采集",
            target_scope=f"最近 {args.recent_days} 天未关联内容作品的平台发布",
        )
    return manifest_path, manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create and link cross-platform content works.")
    parser.add_argument("--recent-days", type=int, default=14, help="Only process unlinked videos this recent; 0 means all.")
    parser.add_argument("--video-record-id", action="append", help="Restrict processing to one or more video records.")
    parser.add_argument("--pending-score", type=float, default=0.62)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> None:
    manifest_path, manifest = sync(parse_args())
    print(json.dumps({"manifest": str(manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
    if manifest["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
