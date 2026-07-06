import argparse
import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

import download_bili_following_latest as bili
import platform_schema as ps


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
FAVORITES_ROOT = ROOT / "downloads" / "favorites"

PLATFORM_LABELS = {
    "bilibili": ps.PLATFORM_BILI,
    "douyin": ps.PLATFORM_DOUYIN,
    "xiaohongshu": ps.PLATFORM_XIAOHONGSHU,
}

FAVORITE_VIDEO_LINK_FIELD = "关联视频"
VIDEO_FAVORITE_LINK_FIELD = "关联收藏"

VIDEO_WRITE_FIELDS = [
    "视频标题",
    "平台",
    "平台视频ID",
    "AID",
    "视频链接",
    VIDEO_FAVORITE_LINK_FIELD,
    "发布时间",
    "时长秒",
    "视频文件路径",
    "元数据文件路径",
    "视频文案路径",
    "封面文件路径",
    "评论文件路径",
    "评论抓取状态",
    "已抓评论数",
    "视频下载状态",
    "音频状态",
    "转写状态",
    "最近采集时间",
    "内容去重状态",
    "内容去重说明",
]


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def load_json(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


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


def create_field(config, table_id, spec, *, dry_run=False):
    if dry_run:
        return {"dry_run": True, "table_id": table_id, "spec": spec}
    return bili.run_lark(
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


def ensure_favorite_video_link_fields(config, *, dry_run=False):
    favorites_table = config["tables"]["favorites"]["table_id"]
    videos_table = config["tables"]["videos"]["table_id"]
    favorite_fields = bili.field_names(config, favorites_table)
    video_fields = bili.field_names(config, videos_table)
    changes = []

    if FAVORITE_VIDEO_LINK_FIELD not in favorite_fields:
        spec = {
            "type": "link",
            "name": FAVORITE_VIDEO_LINK_FIELD,
            "link_table": videos_table,
            "bidirectional": True,
            "bidirectional_link_field_name": VIDEO_FAVORITE_LINK_FIELD,
        }
        create_field(config, favorites_table, spec, dry_run=dry_run)
        changes.append({"table": "收藏", "field": FAVORITE_VIDEO_LINK_FIELD, "bidirectional_to": VIDEO_FAVORITE_LINK_FIELD})

    if not dry_run and changes:
        favorite_fields = bili.field_names(config, favorites_table)
        video_fields = bili.field_names(config, videos_table)

    if VIDEO_FAVORITE_LINK_FIELD not in video_fields:
        if dry_run:
            changes.append({"table": "视频", "field": VIDEO_FAVORITE_LINK_FIELD, "dry_run": True})
        else:
            raise RuntimeError(
                f"Expected Feishu to create reverse link field {VIDEO_FAVORITE_LINK_FIELD!r} in 视频 table, but it was not found."
            )
    return favorite_fields, video_fields, changes


def latest_manifest(pattern):
    candidates = sorted(MANIFEST_ROOT.glob(pattern), key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise FileNotFoundError(f"No manifest matched {pattern} under {MANIFEST_ROOT}")
    return candidates[-1]


def extract_id_from_url(platform, url):
    text = str(url or "")
    if platform == "bilibili":
        match = re.search(r"(BV[0-9A-Za-z]{10})", text)
    elif platform == "douyin":
        match = re.search(r"/video/(\d+)", text)
    elif platform == "xiaohongshu":
        match = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{20,32})", text)
    else:
        match = None
    return match.group(1) if match else ""


def link_ids(value):
    ids = []
    if not isinstance(value, list):
        return ids
    for item in value:
        if isinstance(item, dict) and item.get("id"):
            ids.append(str(item["id"]))
    return ids


def merge_link_ids(value, record_id):
    ids = link_ids(value)
    if record_id and record_id not in ids:
        ids.append(record_id)
    return [{"id": item} for item in ids]


def cell_empty(value):
    if value is None:
        return True
    if value == "":
        return True
    if isinstance(value, list) and not value:
        return True
    return False


def load_video_rows(config, video_field_map):
    fields = [
        field
        for field in [
            "视频标题",
            "平台",
            "平台视频ID",
            "视频链接",
            VIDEO_FAVORITE_LINK_FIELD,
            "AID",
            "发布时间",
            "时长秒",
            "视频文件路径",
            "元数据文件路径",
            "视频文案路径",
            "封面文件路径",
            "评论抓取状态",
            "已抓评论数",
            "视频下载状态",
            "最近采集时间",
            "内容去重状态",
            "内容去重说明",
        ]
        if field in video_field_map
    ]
    rows = bili.list_records(config, config["tables"]["videos"]["table_id"], fields)
    by_key = {}
    for row in rows:
        platform = ps.video_platform(row)
        platform_id = ps.video_platform_id(row)
        if platform and platform_id:
            by_key[(platform, platform_id)] = row
        link_platform_id = extract_id_from_url(platform, ps.cell_text(row.get("视频链接")))
        if platform and link_platform_id:
            by_key.setdefault((platform, link_platform_id), row)
    return rows, by_key


def load_favorite_rows(config, favorite_field_map):
    fields = [field for field in ["收藏名称", "平台", FAVORITE_VIDEO_LINK_FIELD] if field in favorite_field_map]
    rows = bili.list_records(config, config["tables"]["favorites"]["table_id"], fields)
    return {row["_record_id"]: row for row in rows}


def file_or_none(path):
    path = Path(path)
    return path if path.exists() and path.is_file() else None


def first_glob(root, patterns):
    root = Path(root)
    for pattern in patterns:
        found = sorted(root.glob(pattern))
        for path in found:
            if path.is_file():
                return path
    return None


def largest_glob(root, patterns):
    paths = []
    root = Path(root)
    for pattern in patterns:
        paths.extend(path for path in root.glob(pattern) if path.is_file())
    if not paths:
        return None
    return max(paths, key=lambda path: path.stat().st_size)


def parse_bili_publish_at(metadata):
    raw = metadata.get("raw") or {}
    data = raw.get("data") if isinstance(raw, dict) else {}
    ts = metadata.get("timestamp") or metadata.get("pubdate") or (data or {}).get("pubdate") or (data or {}).get("ctime")
    try:
        if ts:
            return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        pass
    upload_date = str(metadata.get("upload_date") or "")
    if re.fullmatch(r"\d{8}", upload_date):
        return f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]} 00:00:00"
    return None


def ffprobe_duration(path):
    if not path:
        return None
    candidates = []
    exe = shutil.which("ffprobe")
    if exe:
        candidates.append(exe)
    bundled = Path(r"C:\ffmpeg\ffmpeg-8.0.1-essentials_build\bin\ffprobe.exe")
    if bundled.exists():
        candidates.append(str(bundled))
    for candidate in candidates:
        try:
            proc = subprocess.run(
                [
                    candidate,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            try:
                return int(round(float(proc.stdout.strip())))
            except ValueError:
                continue
    return None


def clean_title(item, metadata):
    title = str((metadata or {}).get("title") or item.get("title") or "").strip()
    raw_text = str(item.get("raw_text") or "").strip()
    if item.get("platform") == "douyin" and re.fullmatch(r"\d{1,6}", title or "") and raw_text:
        title = raw_text
    if not title:
        title = raw_text or item.get("item_url") or item.get("platform_item_id")
    return re.sub(r"\s+", " ", str(title or "")).strip()[:200]


def description_text(item, metadata):
    raw = (metadata or {}).get("raw") or {}
    data = raw.get("data") if isinstance(raw, dict) else {}
    desc = (data or {}).get("desc") if isinstance(data, dict) else ""
    text = desc or item.get("raw_text") or item.get("title") or ""
    return re.sub(r"\r\n?", "\n", str(text or "")).strip()


def write_description(path, text):
    if not path or not text:
        return None
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or not path.read_text(encoding="utf-8", errors="ignore").strip():
        path.write_text(text, encoding="utf-8")
    return path


def load_optional_json(path):
    if not path:
        return {}
    try:
        return load_json(path)
    except (OSError, json.JSONDecodeError):
        return {}


def find_artifacts(item, download_result=None):
    platform = item["platform"]
    platform_id = item["platform_item_id"]
    base = FAVORITES_ROOT / platform / platform_id
    metadata = {}
    metadata_path = None
    video_path = None
    cover_path = None
    description_path = None
    manifest_path = None

    if platform == "bilibili":
        manifest_path = first_glob(base, ["*/manifest.json", "manifest.json"])
        manifest = load_optional_json(manifest_path)
        files = [Path(path) for path in manifest.get("files", []) if str(path)]
        created = [Path(path) for path in manifest.get("created_files", []) if str(path)]
        video_candidates = [path for path in files + created if path.suffix.lower() == ".mp4" and path.exists()]
        if video_candidates:
            video_path = max(video_candidates, key=lambda path: path.stat().st_size)
        else:
            video_path = largest_glob(base, ["**/*.mp4"])
        metadata_candidates = [path for path in files if path.name == "metadata.json" and path.exists()]
        metadata_path = metadata_candidates[0] if metadata_candidates else first_glob(base, ["*/metadata.json", "metadata.json"])
        cover_candidates = [path for path in files if path.name.lower().startswith("cover.") and path.exists()]
        cover_path = cover_candidates[0] if cover_candidates else first_glob(base, ["*/cover.*", "cover.*"])
        metadata = load_optional_json(metadata_path)
        out_dir = Path(manifest.get("output_folder") or (metadata_path.parent if metadata_path else base))
        description_path = write_description(out_dir / "video-description.txt", description_text(item, metadata))
    elif platform == "douyin":
        video_path = file_or_none(base / "video.mp4") or largest_glob(base, ["*.mp4", "*.m4v", "*.webm", "*.mov"])
        metadata_path = base / "metadata.json"
        metadata = load_optional_json(metadata_path)
        if not metadata:
            metadata = {
                "extractor": "favorites-sync",
                "platform": platform,
                "id": platform_id,
                "title": clean_title(item, {}),
                "webpage_url": item.get("item_url"),
                "source": {
                    "kind": "favorite",
                    "source_record_id": item.get("source_record_id"),
                    "source_name": item.get("source_name"),
                    "favorite_url": item.get("favorite_url"),
                    "rank": item.get("rank"),
                },
                "raw_text": item.get("raw_text") or "",
                "download_result": {
                    "returncode": (download_result or {}).get("returncode"),
                    "seconds": (download_result or {}).get("seconds"),
                },
                "video_path": str(video_path) if video_path else None,
                "created_at": now_str(),
            }
            write_json(metadata_path, metadata)
        description_path = write_description(base / "video-description.txt", description_text(item, metadata))
    elif platform == "xiaohongshu":
        video_path = largest_glob(base, ["**/*.mp4", "**/*.m4v", "**/*.webm", "**/*.mov"])
        metadata_path = first_glob(base, ["**/metadata.json", "**/note.json", "**/snapshot.json"])
        cover_path = first_glob(base, ["**/cover.*", "**/*.jpg", "**/*.png", "**/*.webp"])
        metadata = load_optional_json(metadata_path)
        description_path = write_description(base / "video-description.txt", description_text(item, metadata))

    duration = metadata.get("duration") or metadata.get("duration_seconds")
    if isinstance(metadata.get("entries"), list) and metadata["entries"]:
        duration = duration or metadata["entries"][0].get("duration")
    if not duration and video_path:
        duration = ffprobe_duration(video_path)
    try:
        duration = int(round(float(duration))) if duration is not None else None
    except (TypeError, ValueError):
        duration = None

    raw_data = (metadata.get("raw") or {}).get("data") if isinstance(metadata.get("raw"), dict) else {}
    aid = str(raw_data.get("aid") or metadata.get("aid") or "").strip() if isinstance(raw_data, dict) else str(metadata.get("aid") or "").strip()

    return {
        "base": str(base),
        "video_path": str(video_path) if video_path else None,
        "metadata_path": str(metadata_path) if metadata_path and Path(metadata_path).exists() else None,
        "description_path": str(description_path) if description_path else None,
        "cover_path": str(cover_path) if cover_path else None,
        "manifest_path": str(manifest_path) if manifest_path else None,
        "metadata": metadata,
        "duration": duration,
        "aid": aid or None,
        "published_at": parse_bili_publish_at(metadata) if platform == "bilibili" else None,
    }


def build_download_result_index(download_manifest):
    result = {}
    if not download_manifest:
        return result
    for item in download_manifest.get("results") or []:
        key = (item.get("platform"), str(item.get("platform_item_id") or ""))
        if key[0] and key[1]:
            result[key] = item
    return result


def video_values(item, artifacts, video_field_map):
    platform = item["platform"]
    platform_label = PLATFORM_LABELS[platform]
    metadata = artifacts.get("metadata") or {}
    source_name = item.get("source_name") or item.get("favorite_url") or "收藏"
    values = {
        "视频标题": clean_title(item, metadata),
        "平台": ps.platform_cell(video_field_map, platform_label),
        "平台视频ID": item.get("platform_item_id"),
        "AID": artifacts.get("aid"),
        "视频链接": item.get("item_url"),
        VIDEO_FAVORITE_LINK_FIELD: [{"id": item.get("source_record_id")}]
        if item.get("source_record_id")
        else None,
        "发布时间": artifacts.get("published_at"),
        "时长秒": artifacts.get("duration"),
        "视频文件路径": artifacts.get("video_path"),
        "元数据文件路径": artifacts.get("metadata_path"),
        "视频文案路径": artifacts.get("description_path"),
        "封面文件路径": artifacts.get("cover_path"),
        "评论文件路径": None,
        "评论抓取状态": "未抓取",
        "已抓评论数": 0,
        "视频下载状态": "已下载" if artifacts.get("video_path") else "未下载",
        "音频状态": "未下载",
        "转写状态": "未转写",
        "最近采集时间": now_str(),
        "内容去重状态": "确认独立",
        "内容去重说明": f"来源=收藏夹；收藏={source_name}；按 平台 + 平台视频ID 去重。",
    }
    return {field: value for field, value in values.items() if field in video_field_map and value is not None}


def create_video_records(config, video_field_map, item_values, *, dry_run=False):
    if not item_values:
        return []
    fields = [field for field in VIDEO_WRITE_FIELDS if field in video_field_map]
    rows = [[values.get(field) for field in fields] for values in item_values]
    if dry_run:
        return [f"dry_run_{index}" for index in range(1, len(rows) + 1)]
    data = run_lark_with_json(
        config,
        config["tables"]["videos"]["table_id"],
        "+record-batch-create",
        {"fields": fields, "rows": rows},
        timeout=120,
    )
    return data["data"].get("record_id_list", [])


def update_record(config, table_id, record_id, patch, *, dry_run=False):
    if not patch:
        return None
    if dry_run:
        return {"dry_run": True, "record_id": record_id, "patch": patch}
    return run_lark_with_json(config, table_id, "+record-upsert", patch, record_id=record_id, timeout=120)


def existing_video_patch(existing, values, source_record_id, *, force_paths=False):
    patch = {}
    if VIDEO_FAVORITE_LINK_FIELD in values:
        merged = merge_link_ids(existing.get(VIDEO_FAVORITE_LINK_FIELD), source_record_id)
        if link_ids(merged) != link_ids(existing.get(VIDEO_FAVORITE_LINK_FIELD)):
            patch[VIDEO_FAVORITE_LINK_FIELD] = merged
    for field in ["视频标题", "AID", "发布时间", "时长秒", "视频链接", "元数据文件路径", "视频文案路径", "封面文件路径"]:
        if field in values and values[field] and (force_paths or cell_empty(existing.get(field))):
            patch[field] = values[field]
    if "视频文件路径" in values and values["视频文件路径"] and (force_paths or cell_empty(existing.get("视频文件路径"))):
        patch["视频文件路径"] = values["视频文件路径"]
    if values.get("视频下载状态") == "已下载" and ps.cell_text(existing.get("视频下载状态")) != "已下载":
        patch["视频下载状态"] = "已下载"
    if "评论抓取状态" in values and cell_empty(existing.get("评论抓取状态")):
        patch["评论抓取状态"] = values["评论抓取状态"]
    if "已抓评论数" in values and cell_empty(existing.get("已抓评论数")):
        patch["已抓评论数"] = values["已抓评论数"]
    if "最近采集时间" in values:
        patch["最近采集时间"] = values["最近采集时间"]
    if "内容去重说明" in values and cell_empty(existing.get("内容去重说明")):
        patch["内容去重说明"] = values["内容去重说明"]
    if "内容去重状态" in values and cell_empty(existing.get("内容去重状态")):
        patch["内容去重状态"] = values["内容去重状态"]
    return {field: value for field, value in patch.items() if value is not None}


def update_favorite_links(config, favorite_rows, source_to_video_ids, *, dry_run=False):
    updates = []
    table_id = config["tables"]["favorites"]["table_id"]
    for source_record_id, video_ids in sorted(source_to_video_ids.items()):
        if not source_record_id or not video_ids:
            continue
        existing = favorite_rows.get(source_record_id) or {}
        merged_ids = link_ids(existing.get(FAVORITE_VIDEO_LINK_FIELD))
        for video_id in video_ids:
            if video_id not in merged_ids:
                merged_ids.append(video_id)
        patch = {FAVORITE_VIDEO_LINK_FIELD: [{"id": item} for item in merged_ids]}
        update_record(config, table_id, source_record_id, patch, dry_run=dry_run)
        updates.append({"source_record_id": source_record_id, "linked_video_record_ids": video_ids, "total_links": len(merged_ids)})
    return updates


def sync(args):
    config = bili.load_config()
    favorites_manifest_path = Path(args.favorites_manifest) if args.favorites_manifest else latest_manifest("*-favorites-run.json")
    download_manifest_path = Path(args.download_manifest) if args.download_manifest else None
    if not download_manifest_path and not args.no_download_manifest:
        try:
            download_manifest_path = latest_manifest("*-favorites-download-run.json")
        except FileNotFoundError:
            download_manifest_path = None

    favorites_manifest = load_json(favorites_manifest_path)
    download_manifest = load_json(download_manifest_path) if download_manifest_path else {}
    download_results = build_download_result_index(download_manifest)

    favorite_field_map, video_field_map, schema_changes = ensure_favorite_video_link_fields(config, dry_run=args.dry_run)
    favorite_rows = load_favorite_rows(config, favorite_field_map)
    _, existing_by_key = load_video_rows(config, video_field_map)

    result = {
        "kind": "favorites_feishu_sync",
        "started_at": now_str(),
        "dry_run": args.dry_run,
        "favorites_manifest": str(favorites_manifest_path),
        "download_manifest": str(download_manifest_path) if download_manifest_path else None,
        "schema_changes": schema_changes,
        "created_videos": [],
        "updated_videos": [],
        "skipped_items": [],
        "favorite_updates": [],
    }

    to_create = []
    create_items = []
    source_to_video_ids = {}

    for item in favorites_manifest.get("items") or []:
        platform = item.get("platform")
        platform_id = str(item.get("platform_item_id") or "")
        if platform not in PLATFORM_LABELS or not platform_id:
            result["skipped_items"].append({"item": item, "reason": "missing platform or platform_item_id"})
            continue
        if args.only_downloaded and (download_results.get((platform, platform_id), {}).get("returncode") not in (0, None)):
            result["skipped_items"].append({"platform": platform, "platform_item_id": platform_id, "reason": "download did not succeed"})
            continue

        artifacts = find_artifacts(item, download_results.get((platform, platform_id)))
        if args.only_downloaded and not artifacts.get("video_path"):
            result["skipped_items"].append({"platform": platform, "platform_item_id": platform_id, "reason": "downloaded video file not found"})
            continue
        values = video_values(item, artifacts, video_field_map)
        key = (PLATFORM_LABELS[platform], platform_id)
        existing = existing_by_key.get(key)
        if existing:
            patch = existing_video_patch(existing, values, item.get("source_record_id"), force_paths=args.force_paths)
            update_record(config, config["tables"]["videos"]["table_id"], existing["_record_id"], patch, dry_run=args.dry_run)
            video_record_id = existing["_record_id"]
            result["updated_videos"].append(
                {
                    "record_id": video_record_id,
                    "platform": platform,
                    "platform_item_id": platform_id,
                    "patched_fields": sorted(patch.keys()),
                }
            )
        else:
            to_create.append(values)
            create_items.append({"item": item, "artifacts": artifacts})
            continue

        source_id = item.get("source_record_id")
        if source_id:
            source_to_video_ids.setdefault(source_id, []).append(video_record_id)

    created_ids = create_video_records(config, video_field_map, to_create, dry_run=args.dry_run)
    for created_id, payload in zip(created_ids, create_items):
        item = payload["item"]
        video_record = {
            "record_id": created_id,
            "platform": item.get("platform"),
            "platform_item_id": item.get("platform_item_id"),
            "title": clean_title(item, payload.get("artifacts", {}).get("metadata") or {}),
            "video_path": payload.get("artifacts", {}).get("video_path"),
            "metadata_path": payload.get("artifacts", {}).get("metadata_path"),
        }
        result["created_videos"].append(video_record)
        source_id = item.get("source_record_id")
        if source_id:
            source_to_video_ids.setdefault(source_id, []).append(created_id)

    result["favorite_updates"] = update_favorite_links(config, favorite_rows, source_to_video_ids, dry_run=args.dry_run)
    result["ended_at"] = now_str()
    result["summary"] = {
        "created_videos": len(result["created_videos"]),
        "updated_videos": len(result["updated_videos"]),
        "skipped_items": len(result["skipped_items"]),
        "favorite_rows_linked": len(result["favorite_updates"]),
    }

    output = Path(args.output) if args.output else MANIFEST_ROOT / f"{ts_slug()}-favorites-feishu-sync.json"
    if not output.is_absolute():
        output = ROOT / output
    result["manifest_path"] = str(output)
    write_json(output, result)
    print(json.dumps({"manifest": str(output), "summary": result["summary"]}, ensure_ascii=False, indent=2))
    return result


def parse_args():
    parser = argparse.ArgumentParser(description="Write favorite-source videos into Feishu 视频 table and link them to 收藏 rows.")
    parser.add_argument("--favorites-manifest", help="Path to a *-favorites-run.json manifest. Defaults to the latest one.")
    parser.add_argument("--download-manifest", help="Path to a *-favorites-download-run.json manifest. Defaults to the latest one.")
    parser.add_argument("--no-download-manifest", action="store_true", help="Do not try to load a download manifest.")
    parser.add_argument("--only-downloaded", action="store_true", help="Skip items whose download result explicitly failed.")
    parser.add_argument("--force-paths", action="store_true", help="Overwrite existing local path cells when a video row already exists.")
    parser.add_argument("--output", help="Output sync manifest path.")
    parser.add_argument("--dry-run", action="store_true", help="Print a manifest without writing Feishu records or fields.")
    return parser.parse_args()


if __name__ == "__main__":
    sync(parse_args())
