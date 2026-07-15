from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "feishu-base-config.json"
DEFAULT_DB_PATH = ROOT / "downloads" / "feishu-base" / "feishu-base.sqlite3"
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
MODIFIED_FIELD = "最后修改时间"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


@dataclass(frozen=True)
class TableSpec:
    config_key: str
    local_table: str


TABLES = (
    TableSpec("creators", "creators"),
    TableSpec("favorites", "favorites"),
    TableSpec("video_comments", "video_comments"),
    TableSpec("video_metric_snapshots", "video_metric_snapshots"),
)


def now_str() -> str:
    return datetime.now().strftime(TIME_FORMAT)


def ts_slug() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def load_config(path: Path) -> dict[str, Any]:
    config = json.loads(path.read_text(encoding="utf-8"))
    for key in ("base_token", "profile", "tables"):
        if not config.get(key):
            raise RuntimeError(f"Missing required Feishu config key: {key}")
    missing = [spec.config_key for spec in TABLES if spec.config_key not in config["tables"]]
    if missing:
        raise RuntimeError(f"Missing configured Feishu tables: {', '.join(missing)}")
    return config


def command_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("HERMES_HOME", None)
    env.pop("HERMES_GIT_BASH_PATH", None)
    env["LARK_CLI_NO_PROXY"] = "1"
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def resolve_lark_cli_binary() -> Path:
    configured = os.environ.get("LARK_CLI_BINARY")
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    for name in ("lark-cli.exe", "lark-cli.cmd", "lark-cli.ps1", "lark-cli"):
        found = shutil.which(name)
        if not found:
            continue
        path = Path(found)
        if path.suffix.lower() == ".exe":
            candidates.append(path)
        candidates.append(path.parent / "node_modules" / "@larksuite" / "cli" / "bin" / "lark-cli.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise RuntimeError(
        "Cannot locate the native lark-cli executable. Set LARK_CLI_BINARY to lark-cli.exe."
    )


def run_lark(config: dict[str, Any], base_args: list[str], *, timeout: int = 120) -> dict[str, Any]:
    executable = resolve_lark_cli_binary()
    args = [
        str(executable),
        "--profile",
        config["profile"],
        "base",
        *base_args,
        "--format",
        "json",
    ]
    result = subprocess.run(
        args,
        cwd=ROOT,
        env=command_env(),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if result.returncode != 0:
        # Never persist argv here: it contains the configured Base token.
        raise RuntimeError(
            f"lark-cli failed with exit {result.returncode}; "
            f"stdout={result.stdout[-1000:]!r}; stderr={result.stderr[-2000:]!r}"
        )
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"lark-cli returned malformed JSON: {result.stdout[-2000:]!r}") from exc
    if data.get("ok") is not True:
        raise RuntimeError(f"lark-cli returned not ok: {json.dumps(data, ensure_ascii=False)[:2000]}")
    return data


def field_names(config: dict[str, Any], table_id: str) -> dict[str, dict[str, Any]]:
    data = run_lark(
        config,
        [
            "+field-list",
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--table-id",
            table_id,
        ],
    )
    return {field["name"]: field for field in data["data"]["fields"]}


def parse_time(value: str) -> datetime:
    try:
        return datetime.strptime(value, TIME_FORMAT)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid {MODIFIED_FIELD} value: {value!r}") from exc


def incremental_filter(cursor: str, overlap_minutes: int) -> dict[str, Any]:
    if overlap_minutes < 1:
        raise ValueError("overlap_minutes must be >= 1")
    lower_bound = parse_time(cursor) - timedelta(minutes=overlap_minutes)
    # Base updated_at filters support > but reject >=. Minute precision plus an
    # overlap window makes boundary records safe; SQLite upsert is idempotent.
    return {
        "logic": "and",
        "conditions": [
            [MODIFIED_FIELD, ">", f"ExactDate({lower_bound.strftime('%Y-%m-%d %H:%M')})"]
        ],
    }


def validate_modified_field(config: dict[str, Any], table_id: str) -> list[str]:
    field_map = field_names(config, table_id)
    field = field_map.get(MODIFIED_FIELD)
    if not field:
        raise RuntimeError(f"Table {table_id} is missing required field {MODIFIED_FIELD}")
    if field.get("type") != "updated_at":
        raise RuntimeError(
            f"Table {table_id} field {MODIFIED_FIELD} must be updated_at, got {field.get('type')!r}"
        )
    unsupported = [name for name, item in field_map.items() if item.get("type") == "not_support"]
    if unsupported:
        raise RuntimeError(
            f"Table {table_id} contains unsupported fields that cannot be archived completely: "
            + ", ".join(unsupported)
        )
    return list(field_map)


def fetch_table_records(
    config: dict[str, Any],
    table_id: str,
    *,
    cursor: str | None,
    overlap_minutes: int,
) -> tuple[list[dict[str, Any]], int]:
    field_names = validate_modified_field(config, table_id)
    rows: list[dict[str, Any]] = []
    offset = 0
    pages = 0
    while True:
        args = [
            "+record-list",
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--table-id",
            table_id,
            "--limit",
            "200",
            "--offset",
            str(offset),
            "--sort-json",
            json.dumps([{"field": MODIFIED_FIELD, "desc": False}], ensure_ascii=False),
        ]
        if cursor:
            args.extend(
                [
                    "--filter-json",
                    json.dumps(incremental_filter(cursor, overlap_minutes), ensure_ascii=False),
                ]
            )
        for field_name in field_names:
            args.extend(["--field-id", field_name])
        data = run_lark(config, args, timeout=120)
        payload = data["data"]
        returned_fields = payload.get("fields") or []
        record_ids = payload.get("record_id_list") or []
        values_list = payload.get("data") or []
        if len(record_ids) != len(values_list):
            raise RuntimeError(
                f"Malformed record page for {table_id}: {len(record_ids)} ids, {len(values_list)} rows"
            )
        for record_id, values in zip(record_ids, values_list):
            if len(returned_fields) != len(values):
                raise RuntimeError(
                    f"Malformed record {record_id} in {table_id}: "
                    f"{len(returned_fields)} fields, {len(values)} values"
                )
            fields = dict(zip(returned_fields, values))
            modified_at = fields.get(MODIFIED_FIELD)
            parse_time(modified_at)
            rows.append(
                {
                    "record_id": record_id,
                    "fields": fields,
                    "modified_at": modified_at,
                }
            )
        pages += 1
        if not payload.get("has_more"):
            break
        offset += 200
    return rows, pages


def connect_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=FULL")
    return connection


def ensure_schema(connection: sqlite3.Connection) -> None:
    for spec in TABLES:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {spec.local_table} (
                record_id TEXT PRIMARY KEY,
                fields_json TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                modified_at TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_synced_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{spec.local_table}_modified_at "
            f"ON {spec.local_table}(modified_at)"
        )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_state (
            table_key TEXT PRIMARY KEY,
            table_id TEXT NOT NULL,
            cursor_modified_at TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_runs (
            run_id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            status TEXT NOT NULL,
            mode TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            manifest_path TEXT NOT NULL
        )
        """
    )
    connection.commit()


def load_cursors(connection: sqlite3.Connection) -> dict[str, str | None]:
    rows = connection.execute("SELECT table_key, cursor_modified_at FROM sync_state").fetchall()
    return {row["table_key"]: row["cursor_modified_at"] for row in rows}


def canonical_fields(fields: dict[str, Any]) -> str:
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fields_hash(fields_json: str) -> str:
    return hashlib.sha256(fields_json.encode("utf-8")).hexdigest()


def apply_table_records(
    connection: sqlite3.Connection,
    spec: TableSpec,
    table_id: str,
    records: list[dict[str, Any]],
    *,
    synced_at: str,
    cursor_before: str | None,
) -> dict[str, Any]:
    existing = {
        row["record_id"]: row["payload_hash"]
        for row in connection.execute(
            f"SELECT record_id, payload_hash FROM {spec.local_table}"
        ).fetchall()
    }
    inserted = 0
    updated = 0
    unchanged = 0
    max_modified = cursor_before
    for record in records:
        fields_json = canonical_fields(record["fields"])
        payload_hash = fields_hash(fields_json)
        previous_hash = existing.get(record["record_id"])
        if previous_hash is None:
            inserted += 1
        elif previous_hash == payload_hash:
            unchanged += 1
        else:
            updated += 1
        connection.execute(
            f"""
            INSERT INTO {spec.local_table} (
                record_id, fields_json, payload_hash, modified_at, first_seen_at, last_synced_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(record_id) DO UPDATE SET
                fields_json = excluded.fields_json,
                payload_hash = excluded.payload_hash,
                modified_at = excluded.modified_at,
                last_synced_at = excluded.last_synced_at
            """,
            (
                record["record_id"],
                fields_json,
                payload_hash,
                record["modified_at"],
                synced_at,
                synced_at,
            ),
        )
        if max_modified is None or record["modified_at"] > max_modified:
            max_modified = record["modified_at"]
    connection.execute(
        """
        INSERT INTO sync_state (table_key, table_id, cursor_modified_at, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(table_key) DO UPDATE SET
            table_id = excluded.table_id,
            cursor_modified_at = excluded.cursor_modified_at,
            updated_at = excluded.updated_at
        """,
        (spec.config_key, table_id, max_modified, synced_at),
    )
    return {
        "read": len(records),
        "inserted": inserted,
        "updated": updated,
        "unchanged_overlap": unchanged,
        "cursor_before": cursor_before,
        "cursor_after": max_modified,
    }


def sync_tables(
    config: dict[str, Any],
    connection: sqlite3.Connection,
    *,
    full: bool,
    overlap_minutes: int,
    fetcher: Callable[..., tuple[list[dict[str, Any]], int]] = fetch_table_records,
) -> dict[str, Any]:
    cursors = load_cursors(connection)
    fetched: list[tuple[TableSpec, str, list[dict[str, Any]], int, str | None]] = []
    for spec in TABLES:
        table = config["tables"][spec.config_key]
        table_id = table["table_id"]
        cursor = None if full else cursors.get(spec.config_key)
        records, pages = fetcher(
            config,
            table_id,
            cursor=cursor,
            overlap_minutes=overlap_minutes,
        )
        fetched.append((spec, table_id, records, pages, cursor))

    synced_at = now_str()
    table_results: dict[str, Any] = {}
    with connection:
        for spec, table_id, records, pages, cursor in fetched:
            result = apply_table_records(
                connection,
                spec,
                table_id,
                records,
                synced_at=synced_at,
                cursor_before=cursor,
            )
            result["pages"] = pages
            result["mode"] = "full" if cursor is None else "incremental"
            table_results[spec.config_key] = result
    return table_results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mirror selected Feishu Base tables to a local SQLite database."
    )
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--manifest-output", type=Path)
    parser.add_argument("--full", action="store_true", help="Ignore cursors and read all selected tables.")
    parser.add_argument("--overlap-minutes", type=int, default=2)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.overlap_minutes < 1:
        raise RuntimeError("--overlap-minutes must be >= 1")
    config_path = args.config if args.config.is_absolute() else ROOT / args.config
    db_path = args.db if args.db.is_absolute() else ROOT / args.db
    manifest_path = (
        args.manifest_output if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-feishu-local-sync.json"
    )
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    run_id = ts_slug()
    started_at = now_str()
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "started_at": started_at,
        "ended_at": None,
        "status": "running",
        "requested_mode": "full" if args.full else "incremental_or_bootstrap",
        "database": str(db_path),
        "tables": [spec.config_key for spec in TABLES],
        "results": {},
    }
    write_json_atomic(manifest_path, manifest)
    connection: sqlite3.Connection | None = None
    try:
        config = load_config(config_path)
        connection = connect_db(db_path)
        ensure_schema(connection)
        results = sync_tables(
            config,
            connection,
            full=args.full,
            overlap_minutes=args.overlap_minutes,
        )
        ended_at = now_str()
        summary = {
            "tables": len(results),
            "read": sum(item["read"] for item in results.values()),
            "inserted": sum(item["inserted"] for item in results.values()),
            "updated": sum(item["updated"] for item in results.values()),
            "unchanged_overlap": sum(item["unchanged_overlap"] for item in results.values()),
        }
        manifest.update(
            {
                "ended_at": ended_at,
                "status": "success",
                "results": results,
                "summary": summary,
                "manifest_path": str(manifest_path),
            }
        )
        with connection:
            connection.execute(
                """
                INSERT INTO sync_runs (
                    run_id, started_at, ended_at, status, mode, summary_json, manifest_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    started_at,
                    ended_at,
                    "success",
                    manifest["requested_mode"],
                    json.dumps(summary, ensure_ascii=False, sort_keys=True),
                    str(manifest_path),
                ),
            )
        write_json_atomic(manifest_path, manifest)
        print(json.dumps({"manifest": str(manifest_path), "summary": summary}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        manifest.update(
            {
                "ended_at": now_str(),
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "manifest_path": str(manifest_path),
            }
        )
        write_json_atomic(manifest_path, manifest)
        print(json.dumps(manifest, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
