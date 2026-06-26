import argparse
import json
import re
import tempfile
from datetime import datetime
from pathlib import Path

import download_bili_following_latest as bili


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"


PLATFORM_LABEL = "小红书"


CREATOR_FIELDS = {
    "平台": {
        "type": "select",
        "name": "平台",
        "multiple": True,
        "options": [
            {"name": "B站", "hue": "Blue", "lightness": "Lighter"},
            {"name": "抖音", "hue": "Orange", "lightness": "Lighter"},
            {"name": PLATFORM_LABEL, "hue": "Carmine", "lightness": "Lighter"},
        ],
    },
    "小红书用户ID": {"type": "text", "name": "小红书用户ID"},
    "小红书主页链接": {"type": "text", "name": "小红书主页链接", "style": {"type": "url"}},
    "小红书持续跟踪": {"type": "checkbox", "name": "小红书持续跟踪"},
}


VIDEO_FIELDS = {
    "平台": {
        "type": "select",
        "name": "平台",
        "multiple": False,
        "options": [
            {"name": "B站", "hue": "Blue", "lightness": "Lighter"},
            {"name": "抖音", "hue": "Orange", "lightness": "Lighter"},
            {"name": PLATFORM_LABEL, "hue": "Carmine", "lightness": "Lighter"},
        ],
    },
    "平台视频ID": {"type": "text", "name": "平台视频ID"},
    "视频文件路径": {"type": "text", "name": "视频文件路径"},
    "元数据文件路径": {"type": "text", "name": "元数据文件路径"},
    "视频文案路径": {"type": "text", "name": "视频文案路径"},
    "封面文件路径": {"type": "text", "name": "封面文件路径"},
    "评论文件路径": {"type": "text", "name": "评论文件路径"},
    "已抓评论数": {
        "type": "number",
        "name": "已抓评论数",
        "style": {"type": "plain", "precision": 0, "percentage": False, "thousands_separator": True},
    },
    "内容去重状态": {
        "type": "select",
        "name": "内容去重状态",
        "multiple": False,
        "options": [
            {"name": "确认独立", "hue": "Green"},
            {"name": "待匹配", "hue": "Orange"},
            {"name": "疑似跨平台重复", "hue": "Purple"},
            {"name": "已跳过重复", "hue": "Gray"},
        ],
    },
    "内容去重说明": {"type": "text", "name": "内容去重说明"},
    "视频下载状态": {
        "type": "select",
        "name": "视频下载状态",
        "multiple": False,
        "options": [
            {"name": "未下载", "hue": "Blue"},
            {"name": "已下载", "hue": "Green"},
            {"name": "失败", "hue": "Orange"},
            {"name": "跳过", "hue": "Purple"},
        ],
    },
    "评论抓取状态": {
        "type": "select",
        "name": "评论抓取状态",
        "multiple": False,
        "options": [
            {"name": "未抓取", "hue": "Blue"},
            {"name": "已抓取", "hue": "Green"},
            {"name": "失败", "hue": "Orange"},
            {"name": "跳过", "hue": "Purple"},
        ],
    },
    "音频状态": {
        "type": "select",
        "name": "音频状态",
        "multiple": False,
        "options": [
            {"name": "未下载", "hue": "Blue"},
            {"name": "已下载", "hue": "Green"},
            {"name": "失败", "hue": "Orange"},
            {"name": "跳过", "hue": "Purple"},
        ],
    },
    "转写状态": {
        "type": "select",
        "name": "转写状态",
        "multiple": False,
        "options": [
            {"name": "未转写", "hue": "Blue"},
            {"name": "已转写", "hue": "Green"},
            {"name": "失败", "hue": "Orange"},
            {"name": "无需转写", "hue": "Purple"},
        ],
    },
}


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def load_json(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_manifest(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def latest_xiaohongshu_manifest():
    candidates = sorted(MANIFEST_ROOT.glob("*-xiaohongshu-latest-download.json"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise FileNotFoundError(f"No Xiaohongshu latest manifest found under {MANIFEST_ROOT}")
    return candidates[-1]


def run_lark_with_json(config, table_id, command, payload, *, record_id=None, timeout=120):
    tmp_dir = ROOT / ".tmp-lark"
    tmp_dir.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", dir=tmp_dir, delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False)
        payload_path = Path(handle.name)
    try:
        args = [
            command,
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--table-id",
            table_id,
        ]
        if record_id:
            args.extend(["--record-id", record_id])
        args.extend(["--json", f"@{payload_path.relative_to(ROOT)}"])
        return bili.run_lark(config, args, timeout=timeout)
    finally:
        payload_path.unlink(missing_ok=True)


def copy_field_spec_as_field(spec):
    field = json.loads(json.dumps(spec, ensure_ascii=False))
    field.setdefault("field_id", field.get("name"))
    return field


def ensure_select_option(config, table_id, field_map, field_name, label, *, dry_run=False):
    field = field_map.get(field_name)
    if not field or field.get("type") != "select":
        return []
    options = field.get("options") or []
    option_names = [item.get("name") for item in options if isinstance(item, dict)]
    if label in option_names:
        return []
    addition = {"name": label, "hue": "Carmine", "lightness": "Lighter"}
    if dry_run:
        updated = dict(field)
        updated["options"] = options + [addition]
        field_map[field_name] = updated
        return [label]

    data = bili.run_lark(
        config,
        [
            "+field-get",
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--table-id",
            table_id,
            "--field-id",
            field_name,
        ],
        timeout=60,
    )
    current = (data.get("data") or {}).get("field") or field
    current_options = current.get("options") or []
    if label not in [item.get("name") for item in current_options if isinstance(item, dict)]:
        payload = {
            "type": "select",
            "name": current.get("name") or field_name,
            "multiple": current.get("multiple") is True,
            "options": current_options + [addition],
        }
        bili.run_lark(
            config,
            [
                "+field-update",
                "--as",
                "user",
                "--base-token",
                config["base_token"],
                "--table-id",
                table_id,
                "--field-id",
                current.get("id") or current.get("field_id") or field_name,
                "--json",
                json.dumps(payload, ensure_ascii=False),
                "--yes",
            ],
            timeout=120,
        )
    refreshed = bili.field_names(config, table_id)
    field_map.clear()
    field_map.update(refreshed)
    return [label]


def ensure_fields(config, table_id, specs, *, dry_run=False):
    field_map = bili.field_names(config, table_id)
    changes = {"created_fields": [], "dry_run_create_fields": [], "platform_options_added": [], "dry_run_platform_options": []}
    effective = field_map if not dry_run else dict(field_map)
    for name, spec in specs.items():
        if name in effective:
            continue
        if dry_run:
            effective[name] = copy_field_spec_as_field(spec)
            changes["dry_run_create_fields"].append(name)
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
        changes["created_fields"].append(name)
    if changes["created_fields"]:
        field_map = bili.field_names(config, table_id)
        effective = field_map

    added = ensure_select_option(config, table_id, effective, "平台", PLATFORM_LABEL, dry_run=dry_run)
    if added:
        key = "dry_run_platform_options" if dry_run else "platform_options_added"
        changes[key].extend(added)
    return effective, {key: value for key, value in changes.items() if value}


def select_has(value, option):
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                text = item.get("text") or item.get("name") or item.get("value")
            else:
                text = item
            if str(text or "").strip() == option:
                return True
        return False
    return option in str(value or "")


def platform_value(field_map, label):
    field = field_map.get("平台") or {}
    if field.get("multiple") is True:
        return [label]
    return label


def note_id_from_url(value):
    match = re.search(r"(?:/explore/|/discovery/item/|/search_result/)([0-9a-fA-F]{16,32})", str(value or ""))
    return match.group(1) if match else ""


def iso_to_feishu_datetime(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def author_name(author):
    if isinstance(author, dict):
        for key in ["nickname", "name", "nick_name", "user_name"]:
            if author.get(key):
                return str(author[key]).strip()
    return str(author or "").strip()


def first_media_path(snapshot, suffixes):
    for item in snapshot.get("media_files") or []:
        value = item.get("path") if isinstance(item, dict) else item
        if value and Path(value).suffix.lower() in suffixes:
            return str(value)
    return None


def build_items(download_manifest, *, include_dry_run_items=False):
    entries = list(download_manifest.get("successes") or [])
    if include_dry_run_items:
        entries.extend(download_manifest.get("would_download") or [])
    items = []
    for entry in entries:
        snapshot_path = Path(entry["snapshot_file"])
        if not snapshot_path.is_absolute():
            snapshot_path = ROOT / snapshot_path
        snapshot = load_json(snapshot_path)
        creator = entry.get("creator") or {}
        note_id = str(entry.get("note_id") or snapshot.get("note_id") or "").strip()
        note_url = entry.get("note_url") or snapshot.get("note_url") or ""
        title = str(snapshot.get("title") or entry.get("title") or "").strip()
        if not title:
            title = str(snapshot.get("content") or "")[:80].strip() or note_id
        item = {
            "creator_key": creator.get("key"),
            "creator_name": creator.get("name") or author_name(snapshot.get("author")) or "小红书博主",
            "creator_record_id": creator.get("record_id"),
            "creator_url": creator.get("url") or snapshot.get("profile_input"),
            "user_id": creator.get("user_id"),
            "note_id": note_id,
            "note_url": note_url,
            "title": title,
            "published_at": iso_to_feishu_datetime(snapshot.get("inferred_created_at")),
            "video_path": entry.get("video_path") or first_media_path(snapshot, {".mp4", ".m4v", ".mov", ".webm", ".mkv"}),
            "metadata_path": str(snapshot_path),
            "content_path": entry.get("content_path") or str(snapshot_path.parent / "note-content.txt"),
            "cover_path": entry.get("cover_path") or first_media_path(snapshot, {".jpg", ".jpeg", ".png", ".webp", ".avif"}),
            "note_dir": entry.get("note_dir") or str(snapshot_path.parent),
            "download_manifest_entry": entry,
            "dry_run_item": bool(entry.get("dry_run")),
        }
        if not item["note_id"]:
            item["note_id"] = note_id_from_url(note_url)
        items.append(item)
    return items


def load_creators(config):
    desired = [
        "博主名称",
        "B站MID",
        "主页链接",
        "是否持续跟踪",
        "小红书主页链接",
        "小红书用户ID",
        "小红书持续跟踪",
        "平台",
    ]
    table_id = config["tables"]["creators"]["table_id"]
    available = bili.field_names(config, table_id)
    rows = bili.list_records(config, table_id, [field for field in desired if field in available])
    for row in rows:
        for field in desired:
            row.setdefault(field, None)
    return rows


def load_videos(config):
    desired = [
        "视频标题",
        "BVID",
        "视频链接",
        "关联博主",
        "平台",
        "平台视频ID",
        "内容去重状态",
    ]
    table_id = config["tables"]["videos"]["table_id"]
    available = bili.field_names(config, table_id)
    rows = bili.list_records(config, table_id, [field for field in desired if field in available])
    for row in rows:
        for field in desired:
            row.setdefault(field, None)
    return rows


def find_creator(creators, item):
    if item.get("creator_record_id"):
        for row in creators:
            if row.get("_record_id") == item["creator_record_id"]:
                return row
    user_id = str(item.get("user_id") or "").strip()
    for row in creators:
        if user_id and str(row.get("小红书用户ID") or "").strip() == user_id:
            return row
    name = str(item.get("creator_name") or "").strip().lower()
    for row in creators:
        if name and str(row.get("博主名称") or "").strip().lower() == name:
            return row
    return None


def creator_platforms(row):
    platforms = row.get("平台")
    if isinstance(platforms, list):
        values = [str(item.get("name") if isinstance(item, dict) else item) for item in platforms if item]
    elif platforms:
        values = [str(platforms)]
    else:
        values = []
    if row.get("B站MID") and "B站" not in values:
        values.append("B站")
    if PLATFORM_LABEL not in values:
        values.append(PLATFORM_LABEL)
    return values


def create_creator(config, item, creator_field_map, *, dry_run=False):
    values = {
        "博主名称": item["creator_name"],
        "来源": "手动新增",
        "主页链接": item["creator_url"],
        "B站MID": "",
        "是否持续跟踪": False,
        "小红书主页链接": item["creator_url"],
        "小红书用户ID": item.get("user_id") or "",
        "小红书持续跟踪": True,
        "平台": platform_value(creator_field_map, PLATFORM_LABEL),
        "最近采集时间": now_str(),
    }
    values = {name: value for name, value in values.items() if name in creator_field_map}
    fields = list(values.keys())
    row = [values[field] for field in fields]
    if dry_run:
        return {
            "_record_id": f"dry_creator_{item.get('user_id') or item.get('creator_key')}",
            "博主名称": item["creator_name"],
            "B站MID": "",
            "平台": [PLATFORM_LABEL],
            "dry_run": True,
            "fields": fields,
            "row": row,
        }
    data = run_lark_with_json(
        config,
        config["tables"]["creators"]["table_id"],
        "+record-batch-create",
        {"fields": fields, "rows": [row]},
    )
    record_ids = data.get("data", {}).get("record_id_list") or []
    if not record_ids:
        raise RuntimeError(f"creator create returned no record id: {data}")
    return {"_record_id": record_ids[0], "博主名称": item["creator_name"], "B站MID": "", "平台": [PLATFORM_LABEL]}


def update_creator(config, creator, item, creator_field_map, *, dry_run=False):
    patch = {
        "小红书主页链接": item["creator_url"],
        "小红书用户ID": item.get("user_id") or creator.get("小红书用户ID") or "",
        "小红书持续跟踪": True,
        "平台": platform_value(creator_field_map, PLATFORM_LABEL)
        if creator_field_map.get("平台", {}).get("multiple") is not True
        else creator_platforms(creator),
        "最近采集时间": now_str(),
    }
    patch = {name: value for name, value in patch.items() if name in creator_field_map}
    if dry_run:
        return patch
    run_lark_with_json(
        config,
        config["tables"]["creators"]["table_id"],
        "+record-upsert",
        patch,
        record_id=creator["_record_id"],
        timeout=60,
    )
    return patch


def has_link_to_creator(row, creator_record_id):
    links = row.get("关联博主") or []
    return any(isinstance(link, dict) and link.get("id") == creator_record_id for link in links)


def find_existing_video(videos, item, creator_record_id):
    note_id = str(item.get("note_id") or "").strip()
    for row in videos:
        row_platform = row.get("平台")
        platform_id = str(row.get("平台视频ID") or "").strip()
        link_note_id = note_id_from_url(row.get("视频链接"))
        if note_id and select_has(row_platform, PLATFORM_LABEL) and platform_id == note_id:
            return "same_platform_id", row
        if note_id and select_has(row_platform, PLATFORM_LABEL) and link_note_id == note_id:
            return "same_video_url", row
        if note_id and platform_id == note_id and not row_platform:
            return "same_platform_id_missing_platform", row
    if creator_record_id:
        normalized_title = re.sub(r"\s+", "", str(item.get("title") or "")).lower()
        if normalized_title:
            for row in videos:
                if not has_link_to_creator(row, creator_record_id):
                    continue
                row_title = re.sub(r"\s+", "", str(row.get("视频标题") or "")).lower()
                if row_title and row_title == normalized_title and select_has(row.get("平台"), PLATFORM_LABEL):
                    return "same_creator_title", row
    return None, None


def create_video(config, item, creator, video_field_map, dedupe_status, dedupe_note, *, dry_run=False):
    values = {
        "视频标题": item["title"],
        "平台": platform_value(video_field_map, PLATFORM_LABEL),
        "平台视频ID": item["note_id"],
        "视频链接": item["note_url"],
        "关联博主": [{"id": creator["_record_id"]}],
        "发布时间": item.get("published_at"),
        "时长秒": None,
        "视频文件路径": item.get("video_path"),
        "元数据文件路径": item.get("metadata_path"),
        "视频文案路径": item.get("content_path"),
        "封面文件路径": item.get("cover_path"),
        "音频状态": "跳过",
        "转写状态": "无需转写",
        "视频下载状态": "已下载" if item.get("video_path") else "未下载",
        "评论抓取状态": "未抓取",
        "已抓评论数": 0,
        "最近采集时间": now_str(),
        "内容去重状态": dedupe_status,
        "内容去重说明": dedupe_note[:1000],
    }
    values = {name: value for name, value in values.items() if name in video_field_map}
    fields = list(values.keys())
    row = [values[field] for field in fields]
    if dry_run:
        return {"dry_run": True, "fields": fields, "row": row}
    data = run_lark_with_json(
        config,
        config["tables"]["videos"]["table_id"],
        "+record-batch-create",
        {"fields": fields, "rows": [row]},
    )
    record_ids = data.get("data", {}).get("record_id_list") or []
    if not record_ids:
        raise RuntimeError(f"video create returned no record id: {data}")
    return record_ids[0]


def sync(args):
    started_at = now_str()
    download_manifest_path = Path(args.manifest) if args.manifest else latest_xiaohongshu_manifest()
    if not download_manifest_path.is_absolute():
        download_manifest_path = ROOT / download_manifest_path
    download_manifest = load_json(download_manifest_path)
    items = build_items(download_manifest, include_dry_run_items=args.dry_run)

    config = bili.load_config()
    creators_table = config["tables"]["creators"]["table_id"]
    videos_table = config["tables"]["videos"]["table_id"]

    creator_field_map, creator_changes = ensure_fields(config, creators_table, CREATOR_FIELDS, dry_run=args.dry_run)
    video_field_map, video_changes = ensure_fields(config, videos_table, VIDEO_FIELDS, dry_run=args.dry_run)
    creators = load_creators(config)
    videos = load_videos(config)

    result = {
        "started_at": started_at,
        "ended_at": None,
        "download_manifest": str(download_manifest_path),
        "dry_run": args.dry_run,
        "schema_changes": {"creators": creator_changes, "videos": video_changes},
        "created_creators": [],
        "updated_creators": [],
        "created_videos": [],
        "skipped_videos": [],
        "failures": [],
    }

    for item in items:
        try:
            creator = find_creator(creators, item)
            if creator:
                patch = update_creator(config, creator, item, creator_field_map, dry_run=args.dry_run)
                result["updated_creators"].append(
                    {
                        "name": item["creator_name"],
                        "record_id": creator["_record_id"],
                        "patch": patch if args.dry_run else None,
                    }
                )
            else:
                creator = create_creator(config, item, creator_field_map, dry_run=args.dry_run)
                result["created_creators"].append(
                    {"name": item["creator_name"], "record_id": creator.get("_record_id"), "url": item["creator_url"]}
                )
                if not args.dry_run:
                    creators.append(creator)

            match_type, match_row = find_existing_video(videos, item, creator.get("_record_id"))
            if match_type:
                result["skipped_videos"].append(
                    {
                        "creator": item["creator_name"],
                        "note_id": item["note_id"],
                        "title": item["title"],
                        "reason": match_type,
                        "matched_record_id": match_row.get("_record_id"),
                        "matched_title": match_row.get("视频标题"),
                    }
                )
                continue

            dedupe_note = "小红书视频笔记，未找到相同 note_id 的小红书视频记录。"
            record_id = create_video(config, item, creator, video_field_map, "确认独立", dedupe_note, dry_run=args.dry_run)
            result["created_videos"].append(
                {
                    "creator": item["creator_name"],
                    "record_id": record_id,
                    "note_id": item["note_id"],
                    "title": item["title"],
                    "video_url": item["note_url"],
                }
            )
            if not args.dry_run:
                videos.append(
                    {
                        "_record_id": record_id,
                        "视频标题": item["title"],
                        "平台": PLATFORM_LABEL,
                        "平台视频ID": item["note_id"],
                        "视频链接": item["note_url"],
                        "关联博主": [{"id": creator["_record_id"]}],
                    }
                )
        except Exception as exc:
            result["failures"].append(
                {
                    "creator": item.get("creator_name"),
                    "note_id": item.get("note_id"),
                    "stage": "sync",
                    "error": str(exc)[-2000:],
                }
            )

    result["ended_at"] = now_str()
    result["summary"] = {
        "created_creators": len(result["created_creators"]),
        "updated_creators": len(result["updated_creators"]),
        "created_videos": len(result["created_videos"]),
        "skipped_videos": len(result["skipped_videos"]),
        "failures": len(result["failures"]),
    }
    sync_manifest_path = MANIFEST_ROOT / f"{ts_slug()}-xiaohongshu-feishu-sync.json"
    write_manifest(sync_manifest_path, result)

    if not args.dry_run:
        failure_summary = "; ".join(
            f"{item.get('creator') or ''}/{item.get('note_id') or ''}: {item.get('error') or item.get('stage')}"
            for item in result["failures"][:8]
        )
        skip_summary = "; ".join(
            f"{item.get('creator')}: {item.get('reason')}" for item in result["skipped_videos"][:8]
        )
        summary = "; ".join(part for part in [failure_summary, skip_summary, f"manifest={sync_manifest_path}"] if part)
        bili.create_task_log(
            config,
            started_at,
            result["ended_at"],
            len(result["created_videos"]),
            len(result["failures"]),
            sync_manifest_path,
            summary,
            task_name="小红书本地产物入库",
            task_type="视频列表采集",
            target_scope="downloads/xiaohongshu 本地试跑产物；按 平台=小红书 + 平台视频ID 去重入库",
        )

    return sync_manifest_path, result


def parse_args():
    parser = argparse.ArgumentParser(description="Sync Xiaohongshu download artifacts into Feishu Base.")
    parser.add_argument("--manifest", help="Xiaohongshu latest-download manifest. Defaults to the newest one.")
    parser.add_argument("--dry-run", action="store_true", help="Plan writes without changing Feishu.")
    return parser.parse_args()


def main():
    path, result = sync(parse_args())
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print(f"Manifest: {path}")
    if result["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
