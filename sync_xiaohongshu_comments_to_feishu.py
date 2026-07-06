import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import download_bili_following_latest as bili
import sync_bilibili_comments_to_feishu as bili_comments


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
DEFAULT_OUT_ROOT = ROOT / "downloads" / "xiaohongshu"
COMMENTS_SKILL_SCRIPT = (
    ROOT / ".agents" / "skills" / "xiaohongshu-video-comments-download" / "scripts" / "download-video-comments.mjs"
)
DEPRECATED_COMMENTS_SKILL_SCRIPT = (
    ROOT / ".agents" / "skills" / "废弃" / "xiaohongshu-video-comments-download" / "scripts" / "download-video-comments.mjs"
)
PLATFORM_LABEL = "小红书"


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


COMMENT_EXTRA_FIELDS = {
    "平台": {
        "type": "select",
        "name": "平台",
        "multiple": False,
        "options": [
            {"name": "B站", "hue": "Blue"},
            {"name": "抖音", "hue": "Orange"},
            {"name": PLATFORM_LABEL, "hue": "Carmine"},
        ],
    },
    "平台视频ID": {"type": "text", "name": "平台视频ID"},
}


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


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    tmp.replace(path)


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def latest_xiaohongshu_manifest():
    candidates = sorted(MANIFEST_ROOT.glob("*-xiaohongshu-latest-download.json"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise FileNotFoundError(f"No Xiaohongshu latest manifest found under {MANIFEST_ROOT}")
    return candidates[-1]


def parse_json_from_output(stdout):
    text = str(stdout or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for index in range(len(text) - 1, -1, -1):
        if text[index] != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, (dict, list)):
            return parsed
    raise RuntimeError(f"Unable to parse JSON from output: {redact_secrets(text[-1000:])}")


def run_command(args, *, timeout=120, check=True):
    result = subprocess.run(
        normalize_command(args),
        cwd=ROOT,
        env=command_env(),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    stdout = redact_secrets(result.stdout)
    stderr = redact_secrets(result.stderr)
    if check and result.returncode != 0:
        raise RuntimeError(
            "command failed\n"
            f"args: {[redact_secrets(item) for item in args]}\n"
            f"exit: {result.returncode}\n"
            f"stdout:\n{stdout[-3000:]}\n"
            f"stderr:\n{stderr[-3000:]}"
        )
    return result


def note_id_from_url(value):
    match = re.search(r"(?:/explore/|/discovery/item/|/search_result/)([0-9a-fA-F]{16,32})", str(value or ""))
    return match.group(1) if match else ""


def extract_xhs_user_id(value):
    match = re.search(r"xiaohongshu\.com/user/profile/([^/?#\s)\]]+)", str(value or ""), flags=re.I)
    return match.group(1) if match else ""


def extract_plain_url(value):
    text = str(value or "").replace("&amp;", "&").strip()
    match = re.search(r"https?://[^\s)\]]+", text)
    if not match:
        return text
    return match.group(0).rstrip(").,，。")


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


def build_items_from_manifest(path):
    manifest = load_json(path)
    items = []
    for entry in manifest.get("successes") or []:
        snapshot_path = Path(entry["snapshot_file"])
        if not snapshot_path.is_absolute():
            snapshot_path = ROOT / snapshot_path
        snapshot = load_json(snapshot_path)
        creator = entry.get("creator") or {}
        note_id = str(entry.get("note_id") or snapshot.get("note_id") or "").strip()
        note_dir = Path(entry.get("note_dir") or snapshot_path.parent)
        if not note_dir.is_absolute():
            note_dir = ROOT / note_dir
        profile = creator.get("url") or snapshot.get("profile_input") or ""
        user_id = creator.get("user_id") or extract_xhs_user_id(profile)
        items.append(
            {
                "source": "manifest",
                "note_id": note_id,
                "title": snapshot.get("title") or entry.get("title") or note_id,
                "profile_url": profile,
                "user_id": user_id,
                "creator": creator,
                "note_dir": str(note_dir),
                "output_root": str(note_dir.parent),
                "snapshot_file": str(snapshot_path),
                "video_record_id": None,
            }
        )
    return items


def load_video_items(config, note_id=None, max_videos=None, only_failed=False):
    table_id = config["tables"]["videos"]["table_id"]
    fields = [
        "视频标题",
        "平台",
        "平台视频ID",
        "视频链接",
        "关联博主",
        "评论抓取状态",
        "元数据文件路径",
    ]
    available = bili.field_names(config, table_id)
    rows = bili.list_records(config, table_id, [field for field in fields if field in available])
    out = []
    for row in rows:
        if not select_has(row.get("平台"), PLATFORM_LABEL):
            continue
        row_note_id = str(row.get("平台视频ID") or "").strip() or note_id_from_url(row.get("视频链接"))
        if not row_note_id:
            continue
        if note_id and row_note_id != note_id:
            continue
        if only_failed and not select_has(row.get("评论抓取状态"), "失败"):
            continue
        snapshot_file = row.get("元数据文件路径")
        note_dir = Path(snapshot_file).parent if snapshot_file else DEFAULT_OUT_ROOT / row_note_id
        if not note_dir.is_absolute():
            note_dir = ROOT / note_dir
        profile_url = ""
        user_id = ""
        if snapshot_file and Path(snapshot_file).exists():
            try:
                snapshot = load_json(snapshot_file)
                profile_url = str(snapshot.get("profile_input") or "")
                user_id = extract_xhs_user_id(profile_url)
            except Exception:
                pass
        out.append(
            {
                "source": "feishu_video",
                "note_id": row_note_id,
                "title": row.get("视频标题") or row_note_id,
                "profile_url": profile_url,
                "user_id": user_id,
                "creator": {},
                "note_dir": str(note_dir),
                "output_root": str(note_dir.parent),
                "snapshot_file": snapshot_file,
                "video_record_id": row["_record_id"],
            }
        )
    if max_videos is not None:
        out = out[:max_videos]
    return out


def merge_video_record_ids(config, items):
    if not items:
        return items
    note_ids = {item["note_id"] for item in items if item.get("note_id")}
    rows = load_video_items(config)
    by_note_id = {row["note_id"]: row["video_record_id"] for row in rows if row.get("video_record_id")}
    for item in items:
        if item.get("note_id") in note_ids and not item.get("video_record_id"):
            item["video_record_id"] = by_note_id.get(item["note_id"])
    return items


def note_id_of(note):
    return str(note.get("id") or note.get("note_id") or note.get("noteId") or note.get("note_id_str") or "").strip()


def note_url_of(note):
    return str(note.get("url") or note.get("note_url") or note.get("noteUrl") or note.get("link") or "").strip()


def resolve_signed_note_url(item, args):
    profile = item.get("profile_url") or item.get("user_id")
    if not profile:
        raise RuntimeError(f"Cannot resolve signed Xiaohongshu note URL for {item['note_id']}: missing profile URL/user id")
    result = run_command(
        ["opencli", "xiaohongshu", "user", profile, "--limit", str(args.profile_limit), "-f", "json"],
        timeout=args.opencli_timeout,
        check=True,
    )
    payload = parse_json_from_output(result.stdout)
    notes = payload if isinstance(payload, list) else (payload.get("notes") or payload.get("data") or [])
    for note in notes:
        if note_id_of(note) == item["note_id"]:
            signed_url = note_url_of(note)
            if not signed_url:
                break
            return signed_url
    raise RuntimeError(
        f"Could not find signed note URL for note {item['note_id']} in the first {args.profile_limit} profile notes"
    )


def run_comments_skill(item, signed_url, args):
    if not COMMENTS_SKILL_SCRIPT.exists():
        if DEPRECATED_COMMENTS_SKILL_SCRIPT.exists():
            raise RuntimeError(
                "Xiaohongshu comments skill is deprecated and not active. "
                "Restore or replace .agents/skills/xiaohongshu-video-comments-download before running this sync."
            )
        raise RuntimeError(f"Xiaohongshu comments skill script not found: {COMMENTS_SKILL_SCRIPT}")
    output_root = Path(item["output_root"])
    if not output_root.is_absolute():
        output_root = ROOT / output_root
    output_root.mkdir(parents=True, exist_ok=True)
    cmd = [
        "node",
        str(COMMENTS_SKILL_SCRIPT),
        signed_url,
        "--output",
        str(output_root),
        "--note-id",
        item["note_id"],
        "--cooldown-ms",
        str(args.cooldown_ms),
        "--scroll-delay-ms",
        str(args.scroll_delay_ms),
        "--reply-delay-ms",
        str(args.reply_delay_ms),
        "--image-delay-ms",
        str(args.image_delay_ms),
        "--max-scroll-rounds",
        str(args.max_scroll_rounds),
        "--max-reply-rounds",
        str(args.max_reply_rounds),
    ]
    if args.fetch_first_page_api:
        cmd.append("--fetch-first-page-api")
    if args.no_images:
        cmd.append("--no-images")
    if args.keep_session:
        cmd.append("--keep-session")
    if args.session:
        cmd.extend(["--session", args.session])
    print("[xhs-comments-skill] " + " ".join(redact_secrets(part) for part in cmd))
    result = run_command(cmd, timeout=args.skill_timeout, check=True)
    stdout = redact_secrets(result.stdout)
    stderr = redact_secrets(result.stderr)
    if stdout:
        print(stdout.rstrip())
    if stderr:
        print(stderr.rstrip(), file=sys.stderr)
    return parse_json_from_output(result.stdout)


def normalize_time(value):
    if value in (None, ""):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 10_000_000_000:
        number = number / 1000
    try:
        return datetime.fromtimestamp(number).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return None


def user_field(comment, *keys):
    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    for key in keys:
        if comment.get(key):
            return comment.get(key)
        if user.get(key):
            return user.get(key)
    return ""


def normalize_comment(comment, note_id, rank):
    comment_id = str(comment.get("id") or comment.get("comment_id") or "").strip()
    parent_id = str(comment.get("parent_id") or comment.get("parent_comment_id") or "").strip()
    level = int(comment.get("level") or (2 if parent_id else 1))
    content = str(comment.get("text") or comment.get("content") or comment.get("api_content") or "").strip()
    return {
        "platform": "xiaohongshu",
        "platform_video_id": note_id,
        "comment_id": comment_id,
        "bvid": "",
        "rank": rank,
        "level": level,
        "parent_comment_id": parent_id or "0",
        "root_comment_id": parent_id if level > 1 else comment_id,
        "content": content,
        "nickname": str(comment.get("author") or user_field(comment, "nickname", "nick_name", "name") or "").strip(),
        "user_id": str(comment.get("user_id") or user_field(comment, "user_id", "id", "userId") or "").strip(),
        "sex": "",
        "sign": "",
        "avatar": str(user_field(comment, "avatar", "image", "image_url") or "").strip(),
        "like_count": int(comment.get("likes") or comment.get("like_count") or 0),
        "sub_comment_count": 0,
        "create_time": comment.get("create_time"),
        "create_time_text": comment.get("time"),
        "create_time_iso": normalize_time(comment.get("create_time_iso") or comment.get("create_time")),
        "pictures": comment.get("pictures") or [],
        "raw": comment,
    }


def read_normalized_comments(comments_file, note_id):
    rows = load_json(comments_file)
    if not isinstance(rows, list):
        raise RuntimeError(f"Unexpected comments.json format: {comments_file}")
    return [normalize_comment(comment, note_id, index + 1) for index, comment in enumerate(rows)]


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


def ensure_comment_extra_fields(config, table_id, *, dry_run=False):
    field_map = bili.field_names(config, table_id)
    changes = {"created_fields": [], "dry_run_create_fields": [], "platform_options_added": [], "dry_run_platform_options": []}
    effective = field_map if not dry_run else dict(field_map)
    for name, spec in COMMENT_EXTRA_FIELDS.items():
        if name in effective:
            continue
        if dry_run:
            effective[name] = dict(spec)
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

    platform = effective.get("平台")
    if platform and platform.get("type") == "select":
        options = platform.get("options") or []
        option_names = [item.get("name") for item in options if isinstance(item, dict)]
        if PLATFORM_LABEL not in option_names:
            if dry_run:
                changes["dry_run_platform_options"].append(PLATFORM_LABEL)
            else:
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
                        "平台",
                    ],
                    timeout=60,
                )
                current = (data.get("data") or {}).get("field") or platform
                payload = {
                    "type": "select",
                    "name": current.get("name") or "平台",
                    "multiple": False,
                    "options": (current.get("options") or []) + [{"name": PLATFORM_LABEL, "hue": "Carmine"}],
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
                        current.get("id") or current.get("field_id") or "平台",
                        "--json",
                        json.dumps(payload, ensure_ascii=False),
                        "--yes",
                    ],
                    timeout=120,
                )
                changes["platform_options_added"].append(PLATFORM_LABEL)
                effective = bili.field_names(config, table_id)
    return effective, {key: value for key, value in changes.items() if value}


def list_existing_comment_keys(config, table_id, note_id):
    available = bili.field_names(config, table_id)
    wanted = [field for field in ["平台", "平台视频ID", "评论ID", "评论内容"] if field in available]
    if not wanted:
        return set(), set()
    rows = bili.list_records(config, table_id, wanted)
    ids = set()
    text_keys = set()
    for row in rows:
        if row.get("平台视频ID") and str(row.get("平台视频ID")) != note_id:
            continue
        if row.get("平台") and not select_has(row.get("平台"), PLATFORM_LABEL):
            continue
        comment_id = str(row.get("评论ID") or "").strip()
        if comment_id:
            ids.add(comment_id)
        text = bili_comments.normalize_comment_text(row.get("评论内容"))
        if text:
            text_keys.add(text)
    return ids, text_keys


def comment_to_row(comment, video_record_id, captured_at):
    labels = bili_comments.label_comment(comment)
    return {
        "平台": PLATFORM_LABEL,
        "平台视频ID": comment["platform_video_id"],
        "评论ID": comment["comment_id"],
        "关联视频": [{"id": video_record_id}] if video_record_id else [],
        "评论层级": int(comment.get("level") or 0),
        "父评论ID": str(comment.get("parent_comment_id") or "0"),
        "根评论ID": str(comment.get("root_comment_id") or ""),
        "评论内容": str(comment.get("content") or ""),
        "用户昵称": str(comment.get("nickname") or ""),
        "用户ID": str(comment.get("user_id") or ""),
        "用户性别": "",
        "用户签名": "",
        "头像链接": str(comment.get("avatar") or ""),
        "点赞数": int(comment.get("like_count") or 0),
        "回复数": int(comment.get("sub_comment_count") or 0),
        "评论时间": comment.get("create_time_iso"),
        "采集时间": captured_at,
        "是否高价值": bool(labels and "无效" not in labels and bili_comments.comment_score(comment) >= 20),
        "评论标签": labels,
        "评论洞察备注": bili_comments.insight_note(comment),
    }


def batch_create_comment_records(config, table_id, field_map, comments, video_record_id, captured_at):
    fields = [
        "平台",
        "平台视频ID",
        "评论ID",
        "关联视频",
        "评论层级",
        "父评论ID",
        "根评论ID",
        "评论内容",
        "用户昵称",
        "用户ID",
        "用户性别",
        "用户签名",
        "头像链接",
        "点赞数",
        "回复数",
        "评论时间",
        "采集时间",
        "是否高价值",
        "评论标签",
        "评论洞察备注",
    ]
    fields = [field for field in fields if field in field_map]
    row_dicts = [comment_to_row(comment, video_record_id, captured_at) for comment in comments]
    rows = [[row.get(field) for field in fields] for row in row_dicts]
    created = []
    for start in range(0, len(rows), 200):
        chunk = rows[start : start + 200]
        payload = {"fields": fields, "rows": chunk}
        data = run_lark_with_json(config, table_id, "+record-batch-create", payload, timeout=120)
        created.extend(data.get("data", {}).get("record_id_list") or [])
        time.sleep(0.4)
    return created


def comments_for_table(comments, limit):
    if limit < 0:
        return comments
    if limit == 0:
        return []
    return bili_comments.select_representative_comments(comments, limit)


def sync_one_item(config, item, args, comments_table_id=None):
    signed_url = resolve_signed_note_url(item, args)
    skill_summary = run_comments_skill(item, signed_url, args)
    comments_file = Path(skill_summary["comments_file"])
    full_file = Path(skill_summary["comments_full_file"])
    comments = read_normalized_comments(comments_file, item["note_id"])
    jsonl_path = Path(item["note_dir"]) / "comments.jsonl"
    write_jsonl(jsonl_path, comments)
    full_payload = load_json(full_file) if full_file.exists() else {}
    meta = full_payload.get("meta") or {}
    captured_at = now_str()
    table_comments = comments_for_table(comments, args.max_comment_table_rows)
    created_records = []
    schema_changes = {}

    if not args.local_only and item.get("video_record_id"):
        insights = bili_comments.build_video_insights(comments)
        patch = {
            **insights,
            "评论文件路径": str(jsonl_path),
            "评论抓取状态": "已抓取",
            "已抓评论数": len(comments),
            "评论采集时间": captured_at,
            "评论明细入表数": len(table_comments),
            "评论存储策略": (
                f"小红书评论保存在本地 JSON/JSONL；DOM {meta.get('dom_count')} 条，API matched {meta.get('api_matched')} 条；"
                + ("飞书视频评论表仅保存代表评论。" if args.max_comment_table_rows >= 0 else "飞书视频评论表保存全部评论明细。")
            ),
            "最近采集时间": captured_at,
        }
        bili.update_video_record(config, item["video_record_id"], patch)

    if not args.local_only and item.get("video_record_id") and table_comments:
        field_map, schema_changes = ensure_comment_extra_fields(config, comments_table_id, dry_run=False)
        existing_ids, existing_text_keys = list_existing_comment_keys(config, comments_table_id, item["note_id"])
        new_comments = [
            comment
            for comment in table_comments
            if str(comment.get("comment_id") or "") not in existing_ids
            and bili_comments.normalize_comment_text(comment.get("content")) not in existing_text_keys
        ]
        if new_comments:
            created_records = batch_create_comment_records(
                config,
                comments_table_id,
                field_map,
                new_comments,
                item["video_record_id"],
                captured_at,
            )

    return {
        "note_id": item["note_id"],
        "video_record_id": item.get("video_record_id"),
        "comments_file": str(comments_file),
        "comments_full_file": str(full_file),
        "comments_jsonl": str(jsonl_path),
        "comments_saved": len(comments),
        "table_candidate_rows": len(table_comments),
        "created_comment_records": len(created_records),
        "schema_changes": schema_changes,
        "skill_summary": {key: value for key, value in skill_summary.items() if key not in {"stdout", "stderr"}},
    }


def parse_args():
    parser = argparse.ArgumentParser(description="Fetch Xiaohongshu comments locally and optionally sync them to Feishu.")
    parser.add_argument("--manifest", help="Xiaohongshu latest-download manifest. Defaults to the newest one.")
    parser.add_argument("--latest-download-manifest", action="store_true", help="Use the latest Xiaohongshu download manifest.")
    parser.add_argument("--note-id", help="Only sync one Xiaohongshu note id from the Feishu video table.")
    parser.add_argument("--profile-url", help="Profile URL/user id override when --note-id cannot resolve one from metadata.")
    parser.add_argument("--max-videos", type=int, default=1)
    parser.add_argument("--only-failed", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Plan items only; do not open browser or write Feishu.")
    parser.add_argument("--local-only", action="store_true", help="Fetch comments locally without updating Feishu video/comment tables.")
    parser.add_argument(
        "--max-comment-table-rows",
        type=int,
        default=30,
        help="Max representative comment rows written to the Feishu comments table. Use 0 for no detail rows, -1 for all rows.",
    )
    parser.add_argument("--profile-limit", type=int, default=20)
    parser.add_argument("--opencli-timeout", type=int, default=120)
    parser.add_argument("--skill-timeout", type=int, default=900)
    parser.add_argument("--cooldown-ms", type=int, default=120000)
    parser.add_argument("--scroll-delay-ms", type=int, default=3500)
    parser.add_argument("--reply-delay-ms", type=int, default=900)
    parser.add_argument("--image-delay-ms", type=int, default=1000)
    parser.add_argument("--max-scroll-rounds", type=int, default=28)
    parser.add_argument("--max-reply-rounds", type=int, default=14)
    parser.add_argument("--fetch-first-page-api", action="store_true")
    parser.add_argument("--no-images", action="store_true")
    parser.add_argument("--keep-session", action="store_true")
    parser.add_argument("--session", help="OpenCLI browser session name.")
    parser.add_argument("--manifest-output", help="Manifest path. Defaults to downloads/manifests/<ts>-xiaohongshu-comments-sync.json.")
    return parser.parse_args()


def main():
    args = parse_args()
    started_at = now_str()
    MANIFEST_ROOT.mkdir(parents=True, exist_ok=True)
    config = bili.load_config()
    comments_table_id = (config.get("tables", {}).get("video_comments") or {}).get("table_id")
    if not args.local_only and not args.dry_run and not comments_table_id:
        raise RuntimeError("feishu-base-config.json has no video_comments table_id")

    if args.manifest or args.latest_download_manifest:
        manifest_path = Path(args.manifest) if args.manifest else latest_xiaohongshu_manifest()
        if not manifest_path.is_absolute():
            manifest_path = ROOT / manifest_path
        items = build_items_from_manifest(manifest_path)
        if args.max_videos is not None:
            items = items[: args.max_videos]
    else:
        items = load_video_items(config, note_id=args.note_id, max_videos=args.max_videos, only_failed=args.only_failed)
        manifest_path = None
    if args.profile_url:
        for item in items:
            item["profile_url"] = extract_plain_url(args.profile_url)
            item["user_id"] = extract_xhs_user_id(item["profile_url"]) or item.get("user_id")
    items = merge_video_record_ids(config, items)

    manifest = {
        "started_at": started_at,
        "source_download_manifest": str(manifest_path) if manifest_path else None,
        "dry_run": args.dry_run,
        "local_only": args.local_only,
        "max_comment_table_rows": args.max_comment_table_rows,
        "skill": {
            "name": "xiaohongshu-video-comments-download",
            "script": str(COMMENTS_SKILL_SCRIPT),
        },
        "items": [
            {
                "note_id": item.get("note_id"),
                "title": item.get("title"),
                "profile_url": re.sub(r"xsec_token=[^&\s]+", "xsec_token=<redacted>", str(item.get("profile_url") or "")),
                "video_record_id": item.get("video_record_id"),
                "note_dir": item.get("note_dir"),
            }
            for item in items
        ],
        "successes": [],
        "failures": [],
    }
    output_path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-xiaohongshu-comments-sync.json"
    if not output_path.is_absolute():
        output_path = ROOT / output_path

    if args.dry_run:
        manifest["ended_at"] = now_str()
        manifest["summary"] = {"planned": len(items), "fetched": 0, "failed": 0, "dry_run": True}
    else:
        for item in items:
            try:
                print(f"[xhs-comments] {item['note_id']} {item.get('title') or ''}")
                result = sync_one_item(config, item, args, comments_table_id=comments_table_id)
                manifest["successes"].append(result)
            except Exception as exc:
                error = redact_secrets(str(exc))[-3000:]
                manifest["failures"].append({"note_id": item.get("note_id"), "title": item.get("title"), "error": error})
                if not args.local_only and item.get("video_record_id"):
                    try:
                        bili.update_video_record(
                            config,
                            item["video_record_id"],
                            {"评论抓取状态": "失败", "最近采集时间": now_str()},
                        )
                    except Exception:
                        pass
                print(f"[failed] {item.get('note_id')}: {error}")
        manifest["ended_at"] = now_str()
        manifest["summary"] = {
            "planned": len(items),
            "fetched": len(manifest["successes"]),
            "failed": len(manifest["failures"]),
            "local_only": args.local_only,
            "comment_records_created": sum(item.get("created_comment_records") or 0 for item in manifest["successes"]),
        }
        if not args.local_only:
            bili.create_task_log(
                config,
                started_at,
                manifest["ended_at"],
                len(manifest["successes"]),
                len(manifest["failures"]),
                output_path,
                "; ".join(f"{item.get('note_id')}: {item.get('error')}" for item in manifest["failures"][:8]),
                task_name="同步小红书视频评论",
                task_type="评论采集",
                target_scope="小红书视频笔记评论；完整评论本地 JSON/JSONL，飞书表按代表评论数量限制写入",
            )

    manifest["manifest_path"] = str(output_path)
    write_json(output_path, manifest)
    print(json.dumps({"manifest": str(output_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
    if manifest["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
