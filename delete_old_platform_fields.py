import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import download_bili_following_latest as bili
import platform_schema as ps


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"


TARGETS = {
    "creators": [
        "B站MID",
        "抖音SecUID",
        "小红书用户ID",
        "抖音主页链接",
        "小红书主页链接",
        "抖音持续跟踪",
        "小红书持续跟踪",
    ],
    "videos": ["BVID"],
    "video_comments": ["BVID"],
}


PREFLIGHT_FIELDS = {
    "creators": ["博主名称", "平台", "平台用户ID"],
    "videos": ["平台", "平台视频ID"],
    "video_comments": ["平台", "平台视频ID", "评论ID"],
}


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def field_identifier(field):
    return field.get("id") or field.get("field_id") or field.get("name")


def list_rows(config, table_id, fields):
    available = bili.field_names(config, table_id)
    selected = [field for field in fields if field in available]
    if not selected:
        return [], available
    return bili.list_records(config, table_id, selected), available


def backup_old_fields(config):
    tables = {}
    for table_key, field_names in TARGETS.items():
        table = config["tables"][table_key]
        table_id = table["table_id"]
        field_map = bili.field_names(config, table_id)
        existing_targets = [name for name in field_names if name in field_map]
        rows = []
        if existing_targets:
            for row in bili.list_records(config, table_id, existing_targets):
                values = {name: row.get(name) for name in existing_targets}
                rows.append({"record_id": row.get("_record_id"), "fields": values})
        tables[table_key] = {
            "table_name": table.get("name") or table_key,
            "table_id": table_id,
            "target_fields": field_names,
            "existing_target_fields": existing_targets,
            "missing_target_fields": [name for name in field_names if name not in field_map],
            "field_schema": {name: field_map[name] for name in existing_targets},
            "records": rows,
            "record_count": len(rows),
        }
    return tables


def duplicate_keys(rows, key_fn):
    counts = Counter()
    for row in rows:
        key = key_fn(row)
        if not key or any(not part for part in key):
            continue
        counts[key] += 1
    return [{"key": list(key), "count": count} for key, count in counts.items() if count > 1]


def preflight_creators(config):
    table_id = config["tables"]["creators"]["table_id"]
    rows, available = list_rows(config, table_id, PREFLIGHT_FIELDS["creators"])
    single_platform = 0
    missing_platform = []
    multi_platform = []
    missing_platform_user_id = []
    platform_counts = Counter()
    for row in rows:
        platforms = ps.platform_values(row.get("平台"))
        if len(platforms) == 1:
            single_platform += 1
            platform_counts[platforms[0]] += 1
        elif not platforms:
            missing_platform.append(row.get("_record_id"))
        else:
            multi_platform.append(row.get("_record_id"))
        if not ps.creator_platform_id(row, platforms[0] if len(platforms) == 1 else None):
            missing_platform_user_id.append(row.get("_record_id"))
    ok = bool(rows) and not missing_platform and not multi_platform and not missing_platform_user_id
    return {
        "ok": ok,
        "row_count": len(rows),
        "single_platform_count": single_platform,
        "platform_counts": dict(platform_counts),
        "missing_platform": missing_platform,
        "multi_platform": multi_platform,
        "missing_platform_user_id": missing_platform_user_id,
        "available_fields": sorted(available.keys()),
    }


def preflight_videos(config):
    table_id = config["tables"]["videos"]["table_id"]
    rows, available = list_rows(config, table_id, PREFLIGHT_FIELDS["videos"])
    missing_bili_platform_video_id = []
    for row in rows:
        if ps.has_platform(row.get("平台"), ps.PLATFORM_BILI) and not ps.video_platform_id(row):
            missing_bili_platform_video_id.append(row.get("_record_id"))
    duplicates = duplicate_keys(
        rows,
        lambda row: (ps.video_platform(row), ps.video_platform_id(row)),
    )
    ok = bool(rows) and not missing_bili_platform_video_id and not duplicates
    return {
        "ok": ok,
        "row_count": len(rows),
        "missing_bili_platform_video_id": missing_bili_platform_video_id,
        "duplicate_platform_video_ids": duplicates,
        "available_fields": sorted(available.keys()),
    }


def preflight_comments(config):
    table_id = config["tables"]["video_comments"]["table_id"]
    rows, available = list_rows(config, table_id, PREFLIGHT_FIELDS["video_comments"])
    missing_bili_platform_video_id = []
    for row in rows:
        if ps.has_platform(row.get("平台"), ps.PLATFORM_BILI) and not ps.video_platform_id(row):
            missing_bili_platform_video_id.append(row.get("_record_id"))
    duplicates = duplicate_keys(
        rows,
        lambda row: (ps.video_platform(row), ps.video_platform_id(row), str(row.get("评论ID") or "").strip()),
    )
    ok = not missing_bili_platform_video_id and not duplicates
    return {
        "ok": ok,
        "row_count": len(rows),
        "missing_bili_platform_video_id": missing_bili_platform_video_id,
        "duplicate_platform_video_comment_ids": duplicates,
        "available_fields": sorted(available.keys()),
    }


def run_preflight(config):
    checks = {
        "creators": preflight_creators(config),
        "videos": preflight_videos(config),
        "video_comments": preflight_comments(config),
    }
    return {"ok": all(check["ok"] for check in checks.values()), "checks": checks}


def delete_fields(config, backup_tables):
    deleted = []
    missing = []
    failed = []
    for table_key, table_backup in backup_tables.items():
        table_id = table_backup["table_id"]
        for name in table_backup["target_fields"]:
            field = table_backup["field_schema"].get(name)
            if not field:
                missing.append({"table": table_key, "field": name})
                continue
            error = None
            try:
                bili.run_lark(
                    config,
                    [
                        "+field-delete",
                        "--as",
                        "user",
                        "--base-token",
                        config["base_token"],
                        "--table-id",
                        table_id,
                        "--field-id",
                        field_identifier(field),
                        "--yes",
                    ],
                    timeout=120,
                )
            except Exception as exc:
                error = str(exc)[-2000:]
            remaining_fields = bili.field_names(config, table_id)
            if name in remaining_fields:
                failed.append(
                    {
                        "table": table_key,
                        "table_id": table_id,
                        "field": name,
                        "field_id": field_identifier(field),
                        "error": error,
                    }
                )
                continue
            deleted.append(
                {
                    "table": table_key,
                    "table_id": table_id,
                    "field": name,
                    "field_id": field_identifier(field),
                    "api_error_after_delete": error,
                }
            )
    return {"deleted_fields": deleted, "missing_fields": missing, "failed_fields": failed}


def verify_deleted(config):
    verification = {}
    for table_key, field_names in TARGETS.items():
        table = config["tables"][table_key]
        field_map = bili.field_names(config, table["table_id"])
        verification[table_key] = {
            "remaining_target_fields": [name for name in field_names if name in field_map],
            "deleted_target_fields": [name for name in field_names if name not in field_map],
        }
    return verification


def parse_args():
    parser = argparse.ArgumentParser(description="Back up and delete legacy platform-specific Feishu Base fields.")
    parser.add_argument("--apply", action="store_true", help="Actually delete fields after backup and preflight.")
    parser.add_argument(
        "--manifest-output",
        type=Path,
        help="Optional manifest path. Defaults to downloads/manifests/<timestamp>-legacy-field-delete-backup.json.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    config = bili.load_config()
    manifest_path = args.manifest_output or MANIFEST_ROOT / f"{ts_slug()}-legacy-field-delete-backup.json"
    backup_tables = backup_old_fields(config)
    preflight = run_preflight(config)
    manifest = {
        "created_at": now_str(),
        "profile": config.get("profile"),
        "base_token": config.get("base_token"),
        "apply": bool(args.apply),
        "targets": TARGETS,
        "backup": backup_tables,
        "preflight": preflight,
        "deletion": None,
        "verification": None,
    }
    if args.apply:
        if not preflight["ok"]:
            manifest["deletion"] = {"skipped": True, "reason": "preflight_failed"}
            write_json(manifest_path, manifest)
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
            raise SystemExit("Preflight failed; field deletion skipped.")
        manifest["deletion"] = delete_fields(config, backup_tables)
        manifest["verification"] = verify_deleted(config)
    else:
        manifest["deletion"] = {"skipped": True, "reason": "dry_run"}
    write_json(manifest_path, manifest)
    print(json.dumps({"manifest": str(manifest_path), "preflight_ok": preflight["ok"], "apply": args.apply}, ensure_ascii=False))
    if args.apply and any(item["remaining_target_fields"] for item in manifest["verification"].values()):
        raise SystemExit("Some target fields were not deleted; see manifest.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(1)
