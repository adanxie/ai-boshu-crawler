import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

import cross_platform_model as cross_model
import download_bili_following_latest as bili
import platform_schema as ps


ROOT = Path(__file__).resolve().parent
DEFAULT_OUT_ROOT = ROOT / "downloads" / "xiaohongshu"
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
HOME_VIDEO_SKILL_SCRIPT = ROOT / ".agents" / "skills" / "xhs-video-home" / "scripts" / "download_home_videos.py"


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def command_env():
    env = os.environ.copy()
    env.pop("HERMES_HOME", None)
    env.pop("HERMES_GIT_BASH_PATH", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def normalize_command(args):
    if not args:
        return args
    executable = shutil.which(args[0]) or args[0]
    suffix = Path(executable).suffix.lower()
    if suffix in {".cmd", ".bat"}:
        return ["cmd", "/c", executable, *args[1:]]
    return [executable, *args[1:]]


def redact_secrets(value):
    return re.sub(r"xsec_token=[^&\s]+", "xsec_token=<redacted>", str(value or ""))


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or "", encoding="utf-8")


def safe_name(value, max_len=80):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or ""))
    value = re.sub(r"\s+", " ", value).strip(" .")
    return (value or "untitled")[:max_len]


def unique_key(base, used):
    key = safe_name(base, max_len=72).lower()
    key = re.sub(r"[^a-z0-9_.-]+", "_", key)
    key = key.strip("._-") or "xiaohongshu_creator"
    candidate = key
    counter = 2
    while candidate in used:
        candidate = f"{key}_{counter}"
        counter += 1
    used.add(candidate)
    return candidate


def extract_plain_url(value):
    text = str(value or "").replace("&amp;", "&").strip()
    match = re.search(r"https?://[^\s)\]]+", text)
    if not match:
        return text
    return match.group(0).rstrip(").,，。")


def extract_xhs_user_id(value):
    match = re.search(r"xiaohongshu\.com/user/profile/([^/?#\s)\]]+)", str(value or ""), flags=re.I)
    return match.group(1) if match else ""


def normalize_xhs_homepage(value):
    url = extract_plain_url(value)
    user_id = extract_xhs_user_id(url)
    if not user_id:
        user_id = str(value or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{16,32}", user_id):
        raise RuntimeError(f"Xiaohongshu creator URL must contain /user/profile/<user_id>: {redact_secrets(value)}")
    return user_id, f"https://www.xiaohongshu.com/user/profile/{user_id}"


def sanitize_url_for_manifest(value):
    text = str(value or "").replace("&amp;", "&")
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return redact_secrets(text)
    if "xiaohongshu.com" not in parsed.netloc.lower():
        return redact_secrets(text)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    kept = [(key, item) for key, item in query if key.lower() != "xsec_token"]
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(kept), parsed.fragment)
    )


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


def load_feishu_creators(args):
    config = bili.load_config()
    table_id = config["tables"]["creators"]["table_id"]
    available = bili.field_names(config, table_id)
    required = ["博主名称", "平台", "主页链接", "是否持续跟踪"]
    missing = [field for field in required if field not in available]
    if missing:
        raise RuntimeError(
            "Feishu creator table is missing unified creator fields: "
            + ", ".join(missing)
            + ". Add the unified fields in Feishu or restore from the latest legacy-field-delete backup manifest."
        )
    desired = [
        "博主名称",
        "平台用户ID",
        "主页链接",
        "是否持续跟踪",
        "平台",
        cross_model.CREATOR_COLLECTION_STRATEGY_FIELD,
    ]
    rows = bili.list_records(config, table_id, [field for field in desired if field in available])
    used = set()
    creators = []
    for row in rows:
        if not ps.has_platform(row.get("平台"), ps.PLATFORM_XIAOHONGSHU):
            continue
        if not ps.creator_tracking_enabled(row, ps.PLATFORM_XIAOHONGSHU):
            continue
        user_id = ps.creator_platform_id(row, ps.PLATFORM_XIAOHONGSHU)
        homepage = extract_plain_url(ps.creator_home_url(row, ps.PLATFORM_XIAOHONGSHU))
        if not user_id and homepage:
            user_id = extract_xhs_user_id(homepage)
        if not homepage and user_id:
            homepage = f"https://www.xiaohongshu.com/user/profile/{user_id}"
        if not user_id or not homepage:
            print(f"Skip Xiaohongshu creator without user id/homepage: {row.get('博主名称') or row['_record_id']}")
            continue
        key = unique_key(f"xhs_{user_id}", used)
        creators.append(
            {
                "key": key,
                "name": str(row.get("博主名称") or "").strip() or "小红书博主",
                "url": sanitize_url_for_manifest(homepage),
                "user_id": user_id,
                "record_id": row["_record_id"],
                "source": "feishu",
                "platform": "xiaohongshu",
                "collection_strategy": str(
                    row.get(cross_model.CREATOR_COLLECTION_STRATEGY_FIELD) or ""
                ).strip(),
            }
        )
    if args.max_creators is not None:
        creators = creators[: args.max_creators]
    return creators


def load_direct_creators(args):
    used = set()
    creators = []
    for index, value in enumerate(args.creator_url or [], start=1):
        user_id, homepage = normalize_xhs_homepage(value)
        creators.append(
            {
                "key": unique_key(f"xhs_{user_id}", used),
                "name": f"小红书博主_{index}",
                "url": homepage,
                "user_id": user_id,
                "record_id": None,
                "source": "direct",
                "platform": "xiaohongshu",
                "collection_strategy": cross_model.CREATOR_STRATEGY_DEFAULT,
            }
        )
    return creators


def load_creators(args):
    creators = []
    if args.from_feishu:
        creators.extend(load_feishu_creators(args))
    creators.extend(load_direct_creators(args))
    return creators


def note_id_from_url(value):
    text = str(value or "")
    match = re.search(r"(?:/explore/|/discovery/item/|/search_result/)([0-9a-fA-F]{16,32})", text)
    return match.group(1) if match else ""


def load_existing_feishu_note_ids(args):
    if not args.skip_existing_feishu:
        return set()
    config = bili.load_config()
    table_id = config["tables"]["videos"]["table_id"]
    available = bili.field_names(config, table_id)
    desired = [field for field in ["平台", "平台视频ID", "视频链接"] if field in available]
    if not desired:
        return set()
    rows = bili.list_records(config, table_id, desired)
    note_ids = set()
    for row in rows:
        platform = row.get("平台")
        platform_id = str(row.get("平台视频ID") or "").strip()
        link_note_id = note_id_from_url(row.get("视频链接"))
        if select_has(platform, "小红书") and platform_id:
            note_ids.add(platform_id)
        if link_note_id and (select_has(platform, "小红书") or not platform_id):
            note_ids.add(link_note_id)
    return note_ids


def run_home_video_batch(creators, existing_note_ids, output_root, args):
    if not HOME_VIDEO_SKILL_SCRIPT.exists():
        raise RuntimeError(f"Xiaohongshu home-video skill script not found: {HOME_VIDEO_SKILL_SCRIPT}")
    stamp = ts_slug()
    request_path = MANIFEST_ROOT / f"{stamp}-xiaohongshu-discovery-request.json"
    discovery_path = MANIFEST_ROOT / f"{stamp}-xiaohongshu-url-discovery.json"
    skill_manifest_path = MANIFEST_ROOT / f"{stamp}-xhs-video-home-batch.json"
    batch_creators = []
    for creator in creators:
        item = dict(creator)
        item["metadata_only"] = (
            item.get("collection_strategy") == cross_model.CREATOR_STRATEGY_METRICS_ONLY
        )
        batch_creators.append(item)
    write_json(
        request_path,
        {
            "platform": "xiaohongshu",
            "created_at": now_str(),
            "creators": batch_creators,
            "existing_note_ids": sorted(existing_note_ids),
            "videos_per_creator": args.videos_per_creator,
            "max_total_videos": args.max_total_videos,
        },
    )
    cmd = [
        sys.executable,
        str(HOME_VIDEO_SKILL_SCRIPT),
        "--batch-input",
        str(request_path),
        "--discovery-manifest-output",
        str(discovery_path),
        "--output-root",
        str(output_root),
        "--profile-limit",
        str(args.limit),
        "--manifest-output",
        str(skill_manifest_path),
        "--profile-dwell-min-ms",
        str(args.profile_dwell_min_ms),
        "--profile-dwell-max-ms",
        str(args.profile_dwell_max_ms),
        "--creator-cooldown-min-ms",
        str(args.creator_cooldown_min_ms),
        "--creator-cooldown-max-ms",
        str(args.creator_cooldown_max_ms),
    ]
    if args.profile_order:
        cmd.append("--profile-order")
    if args.dry_run:
        cmd.append("--skip-download")
    print("[xhs-skill-batch] " + " ".join(redact_secrets(part) for part in cmd))
    result = subprocess.run(
        normalize_command(cmd),
        cwd=ROOT,
        env=command_env(),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=args.skill_timeout * max(1, len(creators)),
    )
    stdout = redact_secrets(result.stdout)
    stderr = redact_secrets(result.stderr)
    if result.returncode not in {0, 1} or not skill_manifest_path.exists():
        raise RuntimeError(
            "Xiaohongshu home-video batch skill failed\n"
            f"exit: {result.returncode}\n"
            f"stdout:\n{stdout[-3000:]}\n"
            f"stderr:\n{stderr[-3000:]}"
        )
    payload = load_json_file(skill_manifest_path)
    print(json.dumps(payload.get("summary") or {}, ensure_ascii=False, indent=2))
    warning_lines = [line for line in stderr.splitlines() if line.strip()]
    if warning_lines:
        print("\n".join(warning_lines[-20:]), file=sys.stderr)
    return {
        "payload": payload,
        "request_manifest": str(request_path),
        "discovery_manifest": str(discovery_path),
        "skill_manifest": str(skill_manifest_path),
        "returncode": result.returncode,
    }


def load_snapshot(snapshot_file):
    path = Path(snapshot_file)
    if not path.exists():
        raise RuntimeError(f"Xiaohongshu note snapshot not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def write_note_content(snapshot_file):
    snapshot_path = Path(snapshot_file)
    snapshot = load_snapshot(snapshot_path)
    note_dir = snapshot_path.parent
    content_path = note_dir / "note-content.txt"
    pieces = []
    if snapshot.get("title"):
        pieces.append(str(snapshot.get("title")))
    if snapshot.get("content"):
        pieces.append(str(snapshot.get("content")))
    tags = snapshot.get("tags") or []
    if tags:
        tag_text = " ".join(str(tag).strip() for tag in tags if str(tag).strip())
        if tag_text:
            pieces.append(tag_text)
    write_text(content_path, "\n\n".join(pieces).strip() + ("\n" if pieces else ""))
    return content_path, snapshot


def media_paths(snapshot):
    paths = []
    for item in snapshot.get("media_files") or []:
        value = item.get("path") if isinstance(item, dict) else item
        if value:
            paths.append(str(value))
    return paths


def first_media_path(snapshot, suffixes):
    for value in media_paths(snapshot):
        if Path(value).suffix.lower() in suffixes:
            return value
    return None


def build_entry(creator, skill_result, index, *, dry_run, skipped_existing=False):
    summary = skill_result["summary"]
    content_path, snapshot = write_note_content(summary["snapshot_file"])
    note_id = str(summary["note_id"])
    note_dir = Path(summary["note_dir"])
    resource_manifest_path = snapshot.get("resource_pack_manifest")
    resource_manifest = {}
    if resource_manifest_path and Path(resource_manifest_path).exists():
        resource_manifest = load_json_file(resource_manifest_path)
    video_path = (resource_manifest.get("video") or {}).get("path") or first_media_path(snapshot, {".mp4", ".m4v", ".mov", ".webm", ".mkv"})
    entry = {
        "creator": creator,
        "index": index,
        "note_id": note_id,
        "title": snapshot.get("title") or summary.get("title") or "",
        "note_url": sanitize_url_for_manifest(snapshot.get("note_url") or ""),
        "note_dir": str(note_dir),
        "creator_output_root": str(note_dir.parent),
        "snapshot_file": str(summary["snapshot_file"]),
        "content_path": str(content_path),
        "video_path": video_path,
        "cover_path": first_media_path(snapshot, {".jpg", ".jpeg", ".png", ".webp", ".avif"}),
        "metadata_path": resource_manifest.get("metadata_path"),
        "xhs_detail_path": resource_manifest.get("xhs_detail_path"),
        "resource_pack_manifest": resource_manifest_path,
        "media_files": media_paths(snapshot),
        "media_files_count": len(media_paths(snapshot)),
        "inferred_created_at": snapshot.get("inferred_created_at"),
        "selection_strategy": snapshot.get("selection_strategy"),
        "selected_profile_rank": snapshot.get("selected_profile_rank"),
        "browser_driver": summary.get("browser_driver"),
        "dry_run": dry_run,
        "skipped_existing": skipped_existing,
        "metadata_only": creator.get("collection_strategy") == cross_model.CREATOR_STRATEGY_METRICS_ONLY,
    }
    if skill_result.get("stderr_tail"):
        entry["skill_stderr_tail"] = skill_result["stderr_tail"]
    return entry


def load_json_file(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def compact_match_key(value):
    return re.sub(r"\s+", "", str(value or "").strip()).lower()


def creator_match_keys(creator):
    keys = {
        compact_match_key(creator.get("key")),
        compact_match_key(creator.get("name")),
        compact_match_key(creator.get("user_id")),
        compact_match_key(creator.get("record_id")),
        compact_match_key(creator.get("url")),
        compact_match_key(creator.get("homepage_url")),
        compact_match_key(creator.get("小红书主页链接")),
        compact_match_key(creator.get("主页链接")),
    }
    return {key for key in keys if key}


def process_external_browser_manifest(path, creators, existing_note_ids, args, *, max_videos=None):
    payload = load_json_file(path)
    entries = payload.get("parsed") or payload.get("creators") or payload.get("results") or []
    if not isinstance(entries, list):
        raise RuntimeError("--external-browser-manifest must contain a parsed/creators/results list")

    by_key = {}
    for creator in creators:
        for key in creator_match_keys(creator):
            by_key[key] = creator

    results = {
        "successes": [],
        "would_download": [],
        "skipped_existing": [],
        "failures": [],
    }

    for failure in payload.get("failures") or []:
        results["failures"].append({
            "creator": failure.get("creator") or {},
            "index": failure.get("index") or None,
            "error": redact_secrets(str(failure.get("error") or failure))[-3000:],
            "time": failure.get("time") or now_str(),
            "source": "external_browser_manifest",
        })

    written_or_planned = 0
    for entry in entries:
        if max_videos is not None and written_or_planned >= max_videos:
            break
        if not isinstance(entry, dict):
            continue
        creator_payload = entry.get("creator") or entry.get("creator_config") or entry
        candidate_keys = creator_match_keys(creator_payload)
        creator = next((by_key[key] for key in candidate_keys if key in by_key), None)
        if not creator:
            results["failures"].append({
                "creator": creator_payload,
                "index": None,
                "error": "external browser manifest creator did not match loaded Xiaohongshu creators",
                "time": now_str(),
                "source": "external_browser_manifest",
            })
            continue
        selected_items = entry.get("selected") or entry.get("videos") or entry.get("notes") or []
        if isinstance(selected_items, dict):
            selected_items = [selected_items]
        for index, selected in enumerate(selected_items[: args.videos_per_creator], start=1):
            if max_videos is not None and written_or_planned >= max_videos:
                break
            try:
                note_id = str(selected.get("note_id") or "").strip()
                note_dir_value = selected.get("note_dir") or ""
                note_dir = Path(note_dir_value) if note_dir_value else None
                snapshot_file = selected.get("snapshot_file")
                if not snapshot_file and note_dir:
                    snapshot_file = str(note_dir / "note-snapshot.json")
                if not snapshot_file:
                    raise RuntimeError("external browser selected note has no snapshot_file")
                if not note_id and snapshot_file:
                    snapshot = load_snapshot(snapshot_file)
                    note_id = str(snapshot.get("note_id") or "").strip()
                if not note_id:
                    raise RuntimeError("external browser selected note has no note_id")
                if args.skip_existing_feishu and note_id in existing_note_ids:
                    skill_result = {
                        "summary": {
                            "note_id": note_id,
                            "title": selected.get("title") or "",
                            "note_dir": str(note_dir or Path(snapshot_file).parent),
                            "snapshot_file": str(snapshot_file),
                        }
                    }
                    skipped = build_entry(creator, skill_result, index, dry_run=True, skipped_existing=True)
                    skipped["reason"] = "already_in_feishu"
                    skipped["source"] = "external_browser_manifest"
                    results["skipped_existing"].append(skipped)
                    print(f"[skip external] {creator['key']} {note_id} already in Feishu")
                    continue
                skill_result = {
                        "summary": {
                            "note_id": note_id,
                            "title": selected.get("title") or "",
                            "note_dir": str(note_dir or Path(snapshot_file).parent),
                            "snapshot_file": str(snapshot_file),
                        }
                    }
                item = build_entry(creator, skill_result, index, dry_run=args.dry_run)
                item["source"] = "external_browser_manifest"
                item["selection_reason"] = selected.get("selection_reason") or item.get("selection_strategy")
                if args.dry_run:
                    results["would_download"].append(item)
                    written_or_planned += 1
                    print(f"[dry-run external] {creator['key']} {note_id} {item.get('note_url')}")
                else:
                    if not item.get("video_path") or not Path(item["video_path"]).exists():
                        raise RuntimeError(f"external browser manifest has no local video file for note {note_id}")
                    results["successes"].append(item)
                    existing_note_ids.add(item["note_id"])
                    written_or_planned += 1
                    print(f"[done external] {creator['key']} {item['note_id']} -> {item['video_path']}")
            except Exception as exc:
                results["failures"].append({
                    "creator": creator,
                    "index": index,
                    "error": redact_secrets(str(exc))[-3000:],
                    "time": now_str(),
                    "source": "external_browser_manifest",
                })
                print(f"[failed external] {creator['key']} index={index}: {exc}")
    return results


def parse_args():
    parser = argparse.ArgumentParser(description="Download latest Xiaohongshu video notes for tracked creators.")
    parser.add_argument(
        "--from-feishu",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Load creators from the Feishu 博主 table. Enabled by default.",
    )
    parser.add_argument("--creator-url", action="append", help="Xiaohongshu creator homepage URL. Can be repeated.")
    parser.add_argument("--max-creators", type=int, default=None)
    parser.add_argument("--videos-per-creator", type=int, default=1)
    parser.add_argument("--max-total-videos", type=int, default=None)
    parser.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    parser.add_argument("--dry-run", action="store_true", help="Select latest notes and write snapshots, but do not download media.")
    parser.add_argument(
        "--skip-existing-feishu",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Skip notes whose 平台=小红书 + 平台视频ID already exists in Feishu 视频.",
    )
    parser.add_argument("--limit", type=int, default=3, help="Profile note count inspected by the skill.")
    parser.add_argument("--profile-order", action="store_true", help="Use raw profile order instead of note-id timestamp sorting.")
    parser.add_argument("--skill-timeout", type=int, default=600)
    parser.add_argument("--profile-dwell-min-ms", type=int, default=3000)
    parser.add_argument("--profile-dwell-max-ms", type=int, default=7000)
    parser.add_argument("--creator-cooldown-min-ms", type=int, default=15000)
    parser.add_argument("--creator-cooldown-max-ms", type=int, default=30000)
    parser.add_argument(
        "--external-browser-manifest",
        help="Legacy/debug JSON produced by the old Chrome plugin Xiaohongshu video helper. The default daily path uses the active merged home-video skill.",
    )
    parser.add_argument(
        "--export-creators",
        help="Write the loaded Xiaohongshu tracked creators to JSON and exit. Kept for legacy/debug helper flows.",
    )
    parser.add_argument("--manifest-output", help="Manifest path. Defaults to downloads/manifests/<ts>-xiaohongshu-latest-download.json.")
    return parser.parse_args()


def main():
    args = parse_args()
    if args.videos_per_creator < 1:
        raise RuntimeError("--videos-per-creator must be >= 1")
    if args.videos_per_creator != 1 and not args.external_browser_manifest:
        raise RuntimeError("The active two-phase Xiaohongshu path currently requires --videos-per-creator 1")
    MANIFEST_ROOT.mkdir(parents=True, exist_ok=True)
    out_root = Path(args.out_root)
    if not out_root.is_absolute():
        out_root = ROOT / out_root
    out_root.mkdir(parents=True, exist_ok=True)

    started_at = now_str()
    creators = load_creators(args)
    if args.export_creators:
        export_path = Path(args.export_creators)
        if not export_path.is_absolute():
            export_path = ROOT / export_path
        payload = {
            "platform": "xiaohongshu",
            "generated_at": started_at,
            "source": "feishu" if args.from_feishu else "args",
            "creators": creators,
            "summary": {"creators": len(creators)},
        }
        write_json(export_path, payload)
        print(json.dumps({"creators_manifest": str(export_path), "summary": payload["summary"]}, ensure_ascii=False, indent=2))
        return
    existing_note_ids = load_existing_feishu_note_ids(args)
    manifest = {
        "platform": "xiaohongshu",
        "started_at": started_at,
        "dry_run": args.dry_run,
        "out_root": str(out_root),
        "skill": {
            "name": "xhs-video-home",
            "script": str(HOME_VIDEO_SKILL_SCRIPT),
            "mode": "external-browser-manifest" if args.external_browser_manifest else "batch-discover-then-download",
            "browser_driver": "external-browser-manifest" if args.external_browser_manifest else "single-visible-target-raw-cdp",
        },
        "external_browser_manifest": str(Path(args.external_browser_manifest).resolve()) if args.external_browser_manifest else None,
        "creators": creators,
        "successes": [],
        "would_download": [],
        "skipped_existing": [],
        "failures": [],
        "not_attempted_after_stop": [],
        "pending_downloads_count": 0,
    }

    if args.external_browser_manifest:
        result = process_external_browser_manifest(args.external_browser_manifest, creators, existing_note_ids, args, max_videos=args.max_total_videos)
        for key in ["successes", "would_download", "skipped_existing", "failures"]:
            manifest[key].extend(result[key])
        manifest["pending_downloads_count"] = len(manifest["successes"]) + len(manifest["would_download"])
    else:
        batch_result = run_home_video_batch(creators, existing_note_ids, out_root, args)
        payload = batch_result["payload"]
        for key in ["successes", "would_download", "skipped_existing", "failures", "not_attempted_after_stop"]:
            manifest[key].extend(payload.get(key) or [])
        manifest["discovery_request_manifest"] = batch_result["request_manifest"]
        manifest["discovery_manifest"] = batch_result["discovery_manifest"]
        manifest["skill_manifest"] = batch_result["skill_manifest"]
        manifest["discovery_status"] = payload.get("discovery_status")
        manifest["pending_downloads_count"] = int((payload.get("summary") or {}).get("pending_downloads") or 0)

    manifest["ended_at"] = now_str()
    metadata_only_count = sum(1 for item in manifest["successes"] if item.get("metadata_only"))
    manifest["summary"] = {
        "creators": len(creators),
        "pending_downloads": manifest["pending_downloads_count"],
        "downloaded": len(manifest["successes"]),
        "media_downloaded": len(manifest["successes"]) - metadata_only_count,
        "metadata_only": metadata_only_count,
        "would_download": len(manifest["would_download"]),
        "skipped_existing": len(manifest["skipped_existing"]),
        "failed": len(manifest["failures"]),
        "failed_extraction": sum(1 for item in manifest["failures"] if item.get("kind") != "download_error"),
        "failed_download": sum(1 for item in manifest["failures"] if item.get("kind") == "download_error"),
        "not_attempted_after_stop": len(manifest["not_attempted_after_stop"]),
        "discovery_status": manifest.get("discovery_status"),
        "dry_run": args.dry_run,
    }
    manifest_path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-xiaohongshu-latest-download.json"
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    manifest["manifest_path"] = str(manifest_path)
    write_json(manifest_path, manifest)
    print(json.dumps({"manifest": str(manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
    if manifest["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
