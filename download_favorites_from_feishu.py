import argparse
import json
import re
import tempfile
from pathlib import Path

import download_bili_following_latest as bili
import platform_schema as ps
from favorite_link_extractor import PLATFORM_LABELS, extract_links, first_url, now_str, ts_slug, write_json


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"

PLATFORM_KEYS = {
    "B站": "bilibili",
    "哔哩哔哩": "bilibili",
    "bilibili": "bilibili",
    "bili": "bilibili",
    "抖音": "douyin",
    "douyin": "douyin",
    "小红书": "xiaohongshu",
    "xiaohongshu": "xiaohongshu",
    "xhs": "xiaohongshu",
}

READ_FIELD_CANDIDATES = [
    "名称",
    "收藏名称",
    "平台",
    "收藏夹链接",
    "收藏链接",
    "主页链接",
    "链接",
    "是否启用",
    "是否持续跟踪",
    "启用",
    "每次提取数量",
    "每次最多提取数",
    "提取数量",
    "内容类型",
    "备注",
]

WRITE_FIELDS = {
    "last_run_at": ["最近提取时间", "最近采集时间"],
    "status": ["提取状态", "采集状态"],
    "item_count": ["提取数量", "采集数量"],
    "new_count": ["新增待下载数量"],
    "manifest_path": ["提取Manifest路径", "Manifest路径", "manifest路径"],
    "error": ["错误信息", "失败原因"],
}


def cell_text(value):
    return ps.cell_text(value)


def first_field(row, names, default=""):
    for name in names:
        if name in row:
            text = cell_text(row.get(name))
            if text:
                return text
    return default


def first_existing_field(field_map, names):
    for name in names:
        if name in field_map:
            return name
    return None


def parse_platform(row):
    values = ps.platform_values(row.get("平台"))
    candidates = values or [cell_text(row.get("平台"))]
    for value in candidates:
        key = PLATFORM_KEYS.get(str(value).strip()) or PLATFORM_KEYS.get(str(value).strip().lower())
        if key:
            return key
    text = " ".join(str(value) for value in candidates).lower()
    for marker, key in PLATFORM_KEYS.items():
        if marker.lower() in text:
            return key
    return ""


def row_enabled(row):
    present = [name for name in ["是否启用", "是否持续跟踪", "启用"] if name in row]
    if not present:
        return True
    return any(ps.checkbox_enabled(row.get(name)) for name in present)


def parse_limit(row, default_limit):
    value = first_field(row, ["每次提取数量", "每次最多提取数", "提取数量"], "")
    if not value:
        return default_limit
    match = re.search(r"\d+", value)
    if not match:
        return default_limit
    return max(1, int(match.group(0)))


def resolve_favorites_table(config):
    tables = config.get("tables") or {}
    configured = tables.get("favorites") or tables.get("收藏")
    if configured and configured.get("table_id"):
        return configured["table_id"], configured.get("name") or "收藏"
    data = bili.run_lark(
        config,
        ["+table-list", "--as", "user", "--base-token", config["base_token"]],
        timeout=60,
    )
    payload = data.get("data") or {}
    candidates = payload.get("items") or payload.get("tables") or payload.get("table_list") or []
    for table in candidates:
        name = table.get("name") or table.get("table_name")
        table_id = table.get("table_id") or table.get("id")
        if name in {"收藏", "Favorites", "favorites"} and table_id:
            return table_id, name
    raise RuntimeError("Cannot find favorites table. Add config.tables.favorites.table_id or create a table named 收藏.")


def load_favorite_rows(config, table_id):
    field_map = bili.field_names(config, table_id)
    fields = [field for field in READ_FIELD_CANDIDATES if field in field_map]
    if "平台" not in fields:
        raise RuntimeError("收藏 table must contain a 平台 field.")
    if not any(field in fields for field in ["收藏夹链接", "收藏链接", "主页链接", "链接"]):
        raise RuntimeError("收藏 table must contain one URL field: 收藏夹链接, 收藏链接, 主页链接, or 链接.")
    rows = bili.list_records(config, table_id, fields)
    return rows, field_map


def existing_platform_ids(config):
    videos_table = config["tables"]["videos"]["table_id"]
    available = bili.field_names(config, videos_table)
    wanted = [field for field in ["平台", "平台视频ID", "视频链接"] if field in available]
    rows = bili.list_records(config, videos_table, wanted)
    result = {key: set() for key in PLATFORM_LABELS}
    for row in rows:
        pid = cell_text(row.get("平台视频ID"))
        link = cell_text(row.get("视频链接"))
        for platform, label in PLATFORM_LABELS.items():
            if ps.has_platform(row.get("平台"), label):
                if pid:
                    result[platform].add(pid)
                if platform == "bilibili":
                    bvid = re.search(r"(BV[0-9A-Za-z]{10})", link)
                    if bvid:
                        result[platform].add(bvid.group(1))
                elif platform == "douyin":
                    aweme = re.search(r"/video/(\d+)", link)
                    if aweme:
                        result[platform].add(aweme.group(1))
                elif platform == "xiaohongshu":
                    note = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{20,32})", link)
                    if note:
                        result[platform].add(note.group(1))
    return result


def update_favorite_row(config, table_id, field_map, record_id, patch_values, *, dry_run):
    patch = {}
    for key, value in patch_values.items():
        field = first_existing_field(field_map, WRITE_FIELDS.get(key, []))
        if field:
            patch[field] = value
    if not patch:
        return None
    if dry_run:
        return {"record_id": record_id, "patch": patch, "dry_run": True}
    tmp_dir = ROOT / ".tmp-lark"
    tmp_dir.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", dir=tmp_dir, delete=False) as handle:
        json.dump(patch, handle, ensure_ascii=False)
        payload_path = Path(handle.name)
    try:
        bili.run_lark(
            config,
            [
                "+record-upsert",
                "--as",
                "user",
                "--base-token",
                config["base_token"],
                "--table-id",
                table_id,
                "--record-id",
                record_id,
                "--json",
                f"@{payload_path.relative_to(ROOT)}",
            ],
            timeout=60,
        )
    finally:
        payload_path.unlink(missing_ok=True)
    return {"record_id": record_id, "patch": patch}


def source_from_row(row, index, default_limit):
    url = first_url(first_field(row, ["收藏夹链接", "收藏链接", "主页链接", "链接"]))
    name = first_field(row, ["名称", "收藏名称"], f"favorite_{index}")
    return {
        "record_id": row.get("_record_id") or "",
        "name": name,
        "url": url,
        "platform": parse_platform(row),
        "limit": parse_limit(row, default_limit),
        "enabled": row_enabled(row),
        "content_type": first_field(row, ["内容类型"], "all") or "all",
    }


def build_download_plan(items):
    plan = []
    for item in items:
        platform = item["platform"]
        url = item["item_url"]
        if platform == "bilibili":
            plan.append(
                {
                    "platform": platform,
                    "platform_item_id": item["platform_item_id"],
                    "command": [
                        "python",
                        str(bili.BILIBILI_DOWNLOAD_SCRIPT),
                        url,
                        "--out-dir",
                        str(ROOT / "downloads" / "favorites" / "bilibili" / item["platform_item_id"]),
                    ],
                }
            )
        elif platform == "douyin":
            plan.append(
                {
                    "platform": platform,
                    "platform_item_id": item["platform_item_id"],
                    "command": [
                        "python",
                        str(ROOT / ".agents" / "skills" / "douyin-download" / "scripts" / "dy_yt.py"),
                        url,
                        str(ROOT / "downloads" / "favorites" / "douyin" / item["platform_item_id"] / "video.%(ext)s"),
                    ],
                }
            )
        elif platform == "xiaohongshu":
            plan.append(
                {
                    "platform": platform,
                    "platform_item_id": item["platform_item_id"],
                    "command": [
                        "python",
                        str(ROOT / ".agents" / "skills" / "xhs-video-resource-download" / "scripts" / "download_resource_pack.py"),
                        url,
                        "--output-root",
                        str(ROOT / "downloads" / "favorites" / "xiaohongshu"),
                    ],
                }
            )
    return plan


def run(args):
    config = bili.load_config()
    table_id, table_name = resolve_favorites_table(config)
    rows, field_map = load_favorite_rows(config, table_id)
    existing_ids = existing_platform_ids(config)
    run_id = ts_slug()
    combined = {
        "kind": "favorites_run",
        "source": "feishu_favorites_table",
        "table": {"name": table_name, "table_id": table_id},
        "started_at": now_str(),
        "dry_run": args.dry_run,
        "sources": [],
        "items": [],
        "new_items": [],
        "skipped_existing": [],
        "failures": [],
        "source_manifests": [],
    }

    seen = set()
    for index, row in enumerate(rows, start=1):
        source = source_from_row(row, index, args.limit)
        if args.max_sources is not None and len(combined["sources"]) >= args.max_sources:
            break
        if not source["enabled"]:
            continue
        if args.platform and source["platform"] != args.platform:
            continue
        if not source["platform"]:
            combined["failures"].append({"source": source, "error": "unsupported or missing platform"})
            continue
        if not source["url"]:
            combined["failures"].append({"source": source, "error": "missing favorite URL"})
            continue
        combined["sources"].append(source)
        try:
            manifest = extract_links(
                source["platform"],
                source["url"],
                limit=source["limit"],
                source_record_id=source["record_id"],
                source_name=source["name"],
                cdp_proxy_url=args.cdp_proxy_url.rstrip("/"),
                wait_ms=args.wait_ms,
                scroll_rounds=args.scroll_rounds,
                scroll_wait_ms=args.scroll_wait_ms,
                keep_sensitive_url_params=args.keep_sensitive_url_params,
            )
            source_manifest_path = MANIFEST_ROOT / f"{run_id}-{source['platform']}-{source['record_id'] or index}-favorite-links.json"
            manifest["manifest_path"] = str(source_manifest_path)
            write_json(source_manifest_path, manifest)
            combined["source_manifests"].append(str(source_manifest_path))
            new_count = 0
            for item in manifest["items"]:
                key = (item["platform"], item["platform_item_id"])
                if key in seen:
                    continue
                seen.add(key)
                combined["items"].append(item)
                if item["platform_item_id"] in existing_ids[item["platform"]]:
                    skipped = dict(item)
                    skipped["reason"] = "already_in_feishu_videos"
                    combined["skipped_existing"].append(skipped)
                else:
                    combined["new_items"].append(item)
                    new_count += 1
            update_favorite_row(
                config,
                table_id,
                field_map,
                source["record_id"],
                {
                    "last_run_at": now_str(),
                    "status": "提取成功",
                    "item_count": len(manifest["items"]),
                    "new_count": new_count,
                    "manifest_path": str(source_manifest_path),
                    "error": "",
                },
                dry_run=args.dry_run or args.no_writeback,
            )
        except Exception as exc:
            combined["failures"].append({"source": source, "error": str(exc)[-2000:]})
            if source.get("record_id"):
                update_favorite_row(
                    config,
                    table_id,
                    field_map,
                    source["record_id"],
                    {
                        "last_run_at": now_str(),
                        "status": "提取失败",
                        "error": str(exc)[-1000:],
                    },
                    dry_run=args.dry_run or args.no_writeback,
                )

    combined["download_plan"] = build_download_plan(combined["new_items"])
    combined["ended_at"] = now_str()
    combined["summary"] = {
        "sources": len(combined["sources"]),
        "items": len(combined["items"]),
        "new_items": len(combined["new_items"]),
        "skipped_existing": len(combined["skipped_existing"]),
        "failures": len(combined["failures"]),
        "download_plan_items": len(combined["download_plan"]),
    }
    output = Path(args.output) if args.output else MANIFEST_ROOT / f"{run_id}-favorites-run.json"
    if not output.is_absolute():
        output = ROOT / output
    combined["manifest_path"] = str(output)
    write_json(output, combined)
    print(json.dumps({"manifest": str(output), "summary": combined["summary"]}, ensure_ascii=False, indent=2))
    if combined["failures"]:
        raise SystemExit(1)


def parse_args():
    parser = argparse.ArgumentParser(description="Read the Feishu favorites table and extract favorite item links by platform.")
    parser.add_argument("--platform", choices=sorted(PLATFORM_LABELS), help="Only process one platform.")
    parser.add_argument("--limit", type=int, default=20, help="Default per-source extraction limit.")
    parser.add_argument("--max-sources", type=int, default=None)
    parser.add_argument("--output", help="Combined run manifest output path.")
    parser.add_argument("--dry-run", action="store_true", help="Do not write status back to Feishu.")
    parser.add_argument("--no-writeback", action="store_true", help="Skip Feishu favorites row status updates.")
    parser.add_argument("--cdp-proxy-url", default="http://127.0.0.1:3456")
    parser.add_argument("--wait-ms", type=int, default=7000)
    parser.add_argument("--scroll-rounds", type=int, default=4)
    parser.add_argument("--scroll-wait-ms", type=int, default=1400)
    parser.add_argument(
        "--keep-sensitive-url-params",
        action="store_true",
        help="Keep signed query parameters in local manifests. Do not commit or paste the output.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    run(parse_args())
