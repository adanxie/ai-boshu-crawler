from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import cross_platform_model as model
import download_bili_following_latest as bili
from feishu_helpers import write_json_atomic


ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "feishu-base-config.json"


def table_map(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    data = bili.run_lark(
        config,
        ["+table-list", "--as", "user", "--base-token", config["base_token"], "--limit", "100"],
        timeout=60,
    )
    return {item["name"]: item for item in (data.get("data") or {}).get("tables") or []}


def extract_created_table_id(data: dict[str, Any]) -> str:
    payload = data.get("data") or {}
    candidates = [
        payload.get("table_id"),
        (payload.get("table") or {}).get("id"),
        (payload.get("table") or {}).get("table_id"),
        payload.get("id"),
    ]
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.startswith("tbl"):
            return candidate
    raise RuntimeError(f"Table create returned no table id: {json.dumps(data, ensure_ascii=False)[:2000]}")


def ensure_content_table(config: dict[str, Any], *, dry_run: bool) -> tuple[str, list[str]]:
    tables = table_map(config)
    existing = tables.get(model.CONTENT_TABLE_NAME)
    if existing:
        return existing["id"], []
    if dry_run:
        return "dry_content_works", [f"create table {model.CONTENT_TABLE_NAME}"]
    data = bili.run_lark(
        config,
        [
            "+table-create",
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--name",
            model.CONTENT_TABLE_NAME,
            "--fields",
            json.dumps(model.CONTENT_WORK_FIELDS, ensure_ascii=False),
        ],
        timeout=120,
    )
    return extract_created_table_id(data), [f"created table {model.CONTENT_TABLE_NAME}"]


def validate_existing_field(name: str, existing: dict[str, Any], spec: dict[str, Any]) -> None:
    if existing.get("type") != spec.get("type"):
        raise RuntimeError(
            f"Field {name} exists with type={existing.get('type')}, expected type={spec.get('type')}"
        )
    if spec.get("type") == "link" and existing.get("link_table") != spec.get("link_table"):
        raise RuntimeError(
            f"Link field {name} points to {existing.get('link_table')}, expected {spec.get('link_table')}"
        )


def ensure_fields(
    config: dict[str, Any],
    table_id: str,
    specs: dict[str, dict[str, Any]],
    *,
    dry_run: bool,
) -> list[str]:
    existing = bili.field_names(config, table_id) if not table_id.startswith("dry_") else {}
    changes: list[str] = []
    for name, spec in specs.items():
        if name in existing:
            validate_existing_field(name, existing[name], spec)
            continue
        changes.append(f"create field {name} on {table_id}")
        if dry_run:
            continue
        bili.run_lark(
            config,
            [
                "+field-create",
                "--as",
                "user",
                "--base-token",
                config["base_token"],
                "--table-id",
                table_id,
                "--json",
                json.dumps(spec, ensure_ascii=False),
            ],
            timeout=120,
        )
    return changes


def persist_local_config(config: dict[str, Any], content_table_id: str) -> None:
    tables = config.setdefault("tables", {})
    tables[model.CONTENT_TABLE_CONFIG_KEY] = {
        "name": model.CONTENT_TABLE_NAME,
        "table_id": content_table_id,
    }
    checkpoint = config.setdefault("metric_checkpoints", {})
    enabled_from = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    checkpoint.setdefault("enabled_from", enabled_from.strftime("%Y-%m-%d %H:%M:%S"))
    checkpoint.setdefault("max_lag_hours", model.DEFAULT_CHECKPOINT_MAX_LAG_HOURS)
    write_json_atomic(CONFIG_PATH, config)


def migrate(*, dry_run: bool) -> dict[str, Any]:
    config = bili.load_config()
    content_table_id, changes = ensure_content_table(config, dry_run=dry_run)

    video_specs = dict(model.VIDEO_MODEL_FIELDS)
    video_specs[model.CONTENT_WORK_LINK_FIELD] = {
        "type": "link",
        "name": model.CONTENT_WORK_LINK_FIELD,
        "link_table": content_table_id,
        "bidirectional": True,
        "bidirectional_link_field_name": model.CONTENT_WORK_REVERSE_LINK_FIELD,
    }
    snapshot_specs = dict(model.SNAPSHOT_MODEL_FIELDS)
    snapshot_specs[model.CONTENT_WORK_LINK_FIELD] = {
        "type": "link",
        "name": model.CONTENT_WORK_LINK_FIELD,
        "link_table": content_table_id,
    }

    tables = config["tables"]
    changes.extend(
        ensure_fields(config, tables["videos"]["table_id"], video_specs, dry_run=dry_run)
    )
    changes.extend(
        ensure_fields(
            config,
            tables["video_metric_snapshots"]["table_id"],
            snapshot_specs,
            dry_run=dry_run,
        )
    )
    changes.extend(
        ensure_fields(config, tables["creators"]["table_id"], model.CREATOR_MODEL_FIELDS, dry_run=dry_run)
    )

    if not dry_run:
        persist_local_config(config, content_table_id)

    return {
        "dry_run": dry_run,
        "content_table_id": content_table_id,
        "changes": changes,
        "change_count": len(changes),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Add the cross-platform content and metric-checkpoint schema.")
    parser.add_argument("--dry-run", action="store_true", help="Report required schema changes without writing them.")
    return parser.parse_args()


def main() -> None:
    result = migrate(dry_run=parse_args().dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
