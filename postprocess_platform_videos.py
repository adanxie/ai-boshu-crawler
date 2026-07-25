import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import download_bili_following_latest as base
import postprocess_bili_videos as bili_post
import cross_platform_model as cross_model


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
POSTPROCESS_DIRNAME = "postprocess"
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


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


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")


def read_text(path):
    return Path(path).read_text(encoding="utf-8", errors="replace")


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def resolve_path(value):
    text = str(value or "").strip()
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        path = ROOT / path
    return path


def latest_manifest_path(pattern):
    matches = list(MANIFEST_ROOT.glob(pattern))
    if not matches:
        raise RuntimeError(f"no manifest found for pattern: {pattern}")
    return max(matches, key=lambda path: path.stat().st_mtime)


def cell_has_platform(value, platform):
    if platform == "all":
        return True
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                text = item.get("text") or item.get("name") or item.get("value")
            else:
                text = item
            if str(text or "").strip() == platform:
                return True
        return False
    return str(value or "").strip() == platform


def infer_platform(row):
    platform = row.get("平台")
    if isinstance(platform, list) and platform:
        first = platform[0]
        if isinstance(first, dict):
            return str(first.get("text") or first.get("name") or first.get("value") or "")
        return str(first)
    if platform:
        return str(platform)
    return ""


def row_platform_id(row):
    return str(row.get("平台视频ID") or "").strip()


def platform_ids_from_manifest(path):
    if not path:
        return None
    payload = load_json(path)
    ids = []

    def add_id(item):
        if not isinstance(item, dict):
            return
        for key in ["note_id", "aweme_id", "bvid", "platform_video_id"]:
            value = str(item.get(key) or "").strip()
            if value and value not in ids:
                ids.append(value)
                return

    for bucket in ["successes", "downloaded"]:
        for item in payload.get(bucket) or []:
            add_id(item)
    for creator in payload.get("creators") or []:
        for video in creator.get("videos") or []:
            if str(video.get("status") or "").strip() == "downloaded":
                add_id(video)
    if ids:
        return set(ids)

    for bucket in ["would_download", "skipped_existing"]:
        for item in payload.get(bucket) or []:
            add_id(item)
    for creator in payload.get("creators") or []:
        for video in creator.get("videos") or []:
            if str(video.get("status") or "").strip() in {"would_download", "skipped_existing"}:
                add_id(video)
    return set(ids)


def load_video_rows(config):
    fields = [
        "视频标题",
        "平台",
        "平台视频ID",
        "视频链接",
        "视频文件路径",
        "元数据文件路径",
        "时长秒",
        "音频文件路径",
        "音频状态",
        "转写状态",
        "原始文案路径",
        "清洗文案路径",
        "视频文案路径",
        "摘要/选题备注",
        "内容摘要",
        "关键要点",
        cross_model.DOWNLOAD_STRATEGY_FIELD,
    ]
    table_id = config["tables"]["videos"]["table_id"]
    available = base.field_names(config, table_id)
    rows = base.list_records(config, table_id, [field for field in fields if field in available])
    for row in rows:
        for field in fields:
            row.setdefault(field, None)
    return rows


def selected_rows(rows, args):
    manifest_ids = platform_ids_from_manifest(args.download_manifest)
    out = []
    for row in rows:
        if args.record_id and row.get("_record_id") != args.record_id:
            continue
        if args.platform_video_id and row_platform_id(row) != args.platform_video_id:
            continue
        if args.platform != "all" and not cell_has_platform(row.get("平台"), args.platform):
            if infer_platform(row) != args.platform:
                continue
        if manifest_ids is not None and row_platform_id(row) not in manifest_ids:
            continue
        out.append(row)
    if args.max_videos is not None:
        out = out[: args.max_videos]
    return out


def artifact_dir(row):
    metadata_path = resolve_path(row.get("元数据文件路径"))
    if metadata_path and metadata_path.exists():
        return metadata_path.parent
    video_path = resolve_path(row.get("视频文件路径"))
    if video_path and video_path.exists():
        return video_path.parent
    return ROOT / "downloads" / "postprocess" / (row.get("_record_id") or row_platform_id(row) or "unknown")


def path_from_metadata_value(value, base_dir):
    if not value:
        return None
    path = Path(str(value))
    if not path.is_absolute():
        path = base_dir / path
    return path


def metadata_media_paths(row, base_dir):
    metadata_path = resolve_path(row.get("元数据文件路径"))
    if not metadata_path or not metadata_path.exists():
        return []
    try:
        metadata = load_json(metadata_path)
    except Exception:
        return []
    candidates = []
    for item in metadata.get("media_files") or []:
        value = item.get("path") if isinstance(item, dict) else item
        path = path_from_metadata_value(value, base_dir)
        if path:
            candidates.append(path)
    files = metadata.get("files") if isinstance(metadata.get("files"), dict) else {}
    for key in ["video_path", "downloaded_video_path"]:
        path = path_from_metadata_value(files.get(key), base_dir)
        if path:
            candidates.append(path)
    return candidates


def find_media_parts(row):
    base_dir = artifact_dir(row)
    candidates = []
    candidates.extend(metadata_media_paths(row, base_dir))
    video_path = resolve_path(row.get("视频文件路径"))
    canonical_video_exists = bool(
        video_path
        and video_path.exists()
        and video_path.is_file()
        and video_path.stat().st_size > 0
    )
    if video_path:
        candidates.append(video_path)
    if base_dir.exists():
        for path in base_dir.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() not in VIDEO_EXTS:
                continue
            parts = {part.lower() for part in path.parts}
            if POSTPROCESS_DIRNAME in parts or "transcript" in parts or "asr" in parts:
                continue
            candidates.append(path)
    unique = []
    seen = set()
    for path in candidates:
        if not path or path.suffix.lower() not in VIDEO_EXTS or not path.exists() or path.stat().st_size <= 0:
            continue
        if canonical_video_exists and "source_download" in {part.lower() for part in path.parts}:
            continue
        resolved = str(path.resolve()).lower()
        if resolved in seen:
            continue
        seen.add(resolved)
        unique.append(path)
    return sorted(unique, key=lambda path: path.name)


def source_description(row):
    for value in [row.get("视频文案路径"), row.get("元数据文件路径")]:
        path = resolve_path(value)
        if path and path.exists() and path.is_file() and path.suffix.lower() in {".txt", ".md"}:
            return read_text(path)
    metadata_path = resolve_path(row.get("元数据文件路径"))
    if metadata_path and metadata_path.exists():
        try:
            metadata = load_json(metadata_path)
        except Exception:
            return ""
        pieces = []
        for key in ["title", "content", "desc", "description"]:
            if metadata.get(key):
                pieces.append(str(metadata[key]))
        return "\n\n".join(pieces)
    return ""


def row_duration(row, media_parts):
    value = row.get("时长秒")
    try:
        if value:
            return float(value)
    except (TypeError, ValueError):
        pass
    total = 0.0
    found = False
    for path in media_parts:
        duration = bili_post.ffprobe_duration(path)
        if duration:
            total += duration
            found = True
    return total if found else None


def already_processed(row, args):
    if args.force:
        return False
    status = row.get("转写状态")
    if isinstance(status, list):
        status_text = ",".join(str(item) for item in status)
    else:
        status_text = str(status or "")
    raw_path = resolve_path(row.get("原始文案路径"))
    clean_path = resolve_path(row.get("清洗文案路径"))
    return "已转写" in status_text and raw_path and raw_path.exists() and clean_path and clean_path.exists()


def process_video(config, row, args):
    record_id = row["_record_id"]
    platform = infer_platform(row)
    platform_id = row_platform_id(row)
    if row.get(cross_model.DOWNLOAD_STRATEGY_FIELD) == cross_model.DOWNLOAD_STRATEGY_METRICS_ONLY:
        return {
            "status": "skipped_metrics_only",
            "record_id": record_id,
            "platform": platform,
            "platform_video_id": platform_id,
        }
    if already_processed(row, args):
        return {"status": "skipped_existing_transcript", "record_id": record_id, "platform": platform, "platform_video_id": platform_id}

    base_dir = artifact_dir(row)
    post_dir = base_dir / POSTPROCESS_DIRNAME
    media_parts = find_media_parts(row)
    if args.max_parts:
        media_parts = media_parts[: args.max_parts]
    if not media_parts:
        raise RuntimeError(f"no local media files found for record {record_id}")

    if not args.ignore_source_subtitles:
        subtitle_path, subtitle_text = bili_post.load_best_source_subtitle(base_dir, args.min_transcript_chars)
        if subtitle_path:
            raw_path = post_dir / "speech-raw.txt"
            clean_path = post_dir / "speech-clean.txt"
            cleaned_text = bili_post.normalize_transcript(subtitle_text)
            summary_path = post_dir / "summary.md"
            process_manifest_path = post_dir / "postprocess-manifest.json"
            if not args.dry_run:
                write_text(raw_path, f"## Source subtitle ({subtitle_path})\n\n{subtitle_text.strip()}\n")
                write_text(clean_path, cleaned_text + "\n")
                summary = bili_post.summarize_local(row, cleaned_text, source_description(row), {})
                write_text(summary_path, summary["markdown"])
                write_json(
                    process_manifest_path,
                    {
                        "record_id": record_id,
                        "platform": platform,
                        "platform_video_id": platform_id,
                        "processed_at": now_str(),
                        "source": "subtitle",
                        "subtitle_path": str(subtitle_path),
                        "raw_transcript_path": str(raw_path),
                        "clean_transcript_path": str(clean_path),
                        "summary_path": str(summary_path),
                    },
                )
            patch = {
                "音频文件路径": str(subtitle_path),
                "音频状态": "跳过",
                "转写状态": "已转写",
                "原始文案路径": str(raw_path),
                "清洗文案路径": str(clean_path),
                "摘要/选题备注": f"口播稿来源: {platform or '未知平台'} 字幕，未运行 Whisper ASR。",
                "最近采集时间": now_str(),
            }
            if not args.dry_run:
                bili_post.update_video_record(config, record_id, patch)
            return {
                "status": "subtitle_done",
                "record_id": record_id,
                "platform": platform,
                "platform_video_id": platform_id,
                "media_parts": len(media_parts),
                "raw_transcript_path": str(raw_path),
                "clean_transcript_path": str(clean_path),
                "summary_path": str(summary_path),
                "dry_run": args.dry_run,
            }

    duration = row_duration(row, media_parts)
    if args.max_duration_seconds and duration and duration > args.max_duration_seconds:
        patch = {
            "音频状态": "跳过",
            "转写状态": "无需转写",
            "摘要/选题备注": f"跳过 ASR：视频时长 {int(duration)} 秒超过阈值 {args.max_duration_seconds} 秒，且未发现可复用字幕。",
            "最近采集时间": now_str(),
        }
        if not args.dry_run:
            bili_post.update_video_record(config, record_id, patch)
        return {
            "status": "skipped_long",
            "record_id": record_id,
            "platform": platform,
            "platform_video_id": platform_id,
            "duration": duration,
        }

    audio_dir = post_dir / "audio"
    asr_dir = post_dir / "asr"
    audio_manifest = []
    for index, media_path in enumerate(media_parts, start=1):
        audio_path = audio_dir / f"part-{index:03d}.m4a"
        extracted = False if args.dry_run else bili_post.extract_audio(media_path, audio_path, force=args.force_audio or args.force)
        audio_manifest.append(
            {
                "part": index,
                "media_path": str(media_path),
                "audio_path": str(audio_path),
                "duration": bili_post.ffprobe_duration(media_path),
                "extracted": extracted,
            }
        )
    audio_manifest_path = audio_dir / "audio-manifest.json"
    if not args.dry_run:
        write_json(audio_manifest_path, {"record_id": record_id, "platform": platform, "platform_video_id": platform_id, "created_at": now_str(), "parts": audio_manifest})

    if args.audio_only:
        patch = {
            "音频文件路径": str(audio_manifest_path if len(audio_manifest) > 1 else audio_manifest[0]["audio_path"]),
            "音频状态": "已下载",
            "最近采集时间": now_str(),
        }
        if not args.dry_run:
            bili_post.update_video_record(config, record_id, patch)
        return {"status": "audio_done", "record_id": record_id, "platform": platform, "platform_video_id": platform_id, "audio_parts": len(audio_manifest)}

    raw_parts = []
    for item in audio_manifest:
        part = int(item["part"])
        audio_path = Path(item["audio_path"])
        part_asr_dir = asr_dir / f"part-{part:03d}"
        if args.dry_run:
            raw_parts.append((part, None, ""))
            continue
        txt_path = bili_post.transcribe_audio(
            audio_path,
            part_asr_dir,
            model=args.model,
            language=args.language,
            device=args.device,
            threads=args.threads,
            initial_prompt=args.initial_prompt,
            force=args.force_asr or args.force,
        )
        raw_parts.append((part, txt_path, read_text(txt_path)))

    raw_path = post_dir / "speech-raw.txt"
    clean_path = post_dir / "speech-clean.txt"
    summary_path = post_dir / "summary.md"
    process_manifest_path = post_dir / "postprocess-manifest.json"
    if not args.dry_run:
        raw_text = []
        for part, txt_path, text in raw_parts:
            raw_text.append(f"## Part {part:03d} ({txt_path})\n\n{text.strip()}")
        write_text(raw_path, "\n\n".join(raw_text).strip() + "\n")
        cleaned_text = bili_post.normalize_transcript("\n\n".join(text for _, _, text in raw_parts))
        write_text(clean_path, cleaned_text + "\n")
        summary = bili_post.summarize_local(row, cleaned_text, source_description(row), {})
        write_text(summary_path, summary["markdown"])
        write_json(
            process_manifest_path,
            {
                "record_id": record_id,
                "platform": platform,
                "platform_video_id": platform_id,
                "processed_at": now_str(),
                "model": args.model,
                "device": args.device,
                "language": args.language,
                "media_parts": len(media_parts),
                "audio_manifest_path": str(audio_manifest_path),
                "raw_transcript_path": str(raw_path),
                "clean_transcript_path": str(clean_path),
                "summary_path": str(summary_path),
            },
        )
        has_speech = len(re.sub(r"\s+", "", cleaned_text)) >= args.min_transcript_chars
    else:
        has_speech = True

    patch = {
        "音频文件路径": str(audio_manifest_path if len(audio_manifest) > 1 else audio_manifest[0]["audio_path"]),
        "音频状态": "已下载",
        "转写状态": "已转写" if has_speech else "无需转写",
        "原始文案路径": str(raw_path),
        "清洗文案路径": str(clean_path),
        "最近采集时间": now_str(),
    }
    if not args.dry_run:
        bili_post.update_video_record(config, record_id, patch)
    return {
        "status": "processed",
        "record_id": record_id,
        "platform": platform,
        "platform_video_id": platform_id,
        "media_parts": len(media_parts),
        "audio_manifest_path": str(audio_manifest_path),
        "raw_transcript_path": str(raw_path),
        "clean_transcript_path": str(clean_path),
        "summary_path": str(summary_path),
        "dry_run": args.dry_run,
    }


def parse_args():
    parser = argparse.ArgumentParser(description="Platform-neutral local video postprocess: audio extraction, ASR, and transcript path writeback.")
    parser.add_argument(
        "--platform",
        choices=["all", "B站", "抖音", "小红书", "YouTube"],
        default="all",
    )
    parser.add_argument("--record-id")
    parser.add_argument("--platform-video-id", help="Match 平台视频ID.")
    parser.add_argument("--download-manifest", help="Limit processing to IDs present in a platform download manifest.")
    parser.add_argument("--latest-xiaohongshu-download-manifest", action="store_true")
    parser.add_argument("--latest-douyin-download-manifest", action="store_true")
    parser.add_argument("--max-videos", type=int)
    parser.add_argument("--model", default="large-v3-turbo")
    parser.add_argument("--language", default="zh")
    parser.add_argument("--initial-prompt", default="")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--max-duration-seconds", type=int, default=60 * 60)
    parser.add_argument("--include-long", action="store_true")
    parser.add_argument("--min-transcript-chars", type=int, default=30)
    parser.add_argument("--ignore-source-subtitles", action="store_true")
    parser.add_argument("--max-parts", type=int)
    parser.add_argument("--audio-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--force-audio", action="store_true")
    parser.add_argument("--force-asr", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--manifest-output", help="Defaults to downloads/manifests/<ts>-platform-postprocess.json.")
    return parser.parse_args()


def main():
    args = parse_args()
    if args.latest_xiaohongshu_download_manifest:
        args.download_manifest = str(latest_manifest_path("*-xiaohongshu-latest-download.json"))
    if args.latest_douyin_download_manifest:
        args.download_manifest = str(latest_manifest_path("*-douyin-latest-download.json"))
    if args.include_long:
        args.max_duration_seconds = None

    started_at = now_str()
    MANIFEST_ROOT.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-platform-postprocess.json"
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    manifest = {
        "started_at": started_at,
        "platform": args.platform,
        "source_download_manifest": args.download_manifest,
        "model": args.model,
        "device": args.device,
        "dry_run": args.dry_run,
        "successes": [],
        "skipped": [],
        "failures": [],
    }
    write_json(manifest_path, manifest)

    config = base.load_config()
    if not args.dry_run:
        bili_post.ensure_summary_fields(config)
    rows = selected_rows(load_video_rows(config), args)
    for row in rows:
        label = f"{infer_platform(row)}/{row_platform_id(row) or row.get('_record_id')}"
        print(f"[platform-postprocess] {label} {row.get('视频标题') or ''}")
        try:
            result = process_video(config, row, args)
            bucket = "skipped" if result.get("status", "").startswith("skipped") else "successes"
            manifest[bucket].append(result)
            print(f"  {result['status']}")
        except Exception as exc:
            failure = {
                "record_id": row.get("_record_id"),
                "platform": infer_platform(row),
                "platform_video_id": row_platform_id(row),
                "stage": "postprocess",
                "error": str(exc)[-2000:],
            }
            manifest["failures"].append(failure)
            if not args.dry_run and row.get("_record_id"):
                try:
                    bili_post.update_video_record(
                        config,
                        row["_record_id"],
                        {
                            "音频状态": "失败",
                            "转写状态": "失败",
                            "摘要/选题备注": f"后处理失败: {str(exc)[-800:]}",
                            "最近采集时间": now_str(),
                        },
                    )
                except Exception as write_exc:
                    failure["writeback_error"] = str(write_exc)[-1000:]
            print(f"  failed: {str(exc).splitlines()[-1] if str(exc).splitlines() else exc}")
        manifest["ended_at"] = now_str()
        manifest["summary"] = {
            "processed": len(manifest["successes"]),
            "skipped": len(manifest["skipped"]),
            "failed": len(manifest["failures"]),
        }
        write_json(manifest_path, manifest)

    manifest["ended_at"] = now_str()
    manifest["summary"] = {
        "processed": len(manifest["successes"]),
        "skipped": len(manifest["skipped"]),
        "failed": len(manifest["failures"]),
    }
    write_json(manifest_path, manifest)
    print(json.dumps({"manifest": str(manifest_path), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))
    if manifest["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
