import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
WEB_ACCESS_CHECK_DEPS = ROOT / ".agents" / "skills" / "web-access" / "scripts" / "check-deps.mjs"
PLATFORM_LABELS = {
    "bili": "B站",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "youtube": "YouTube",
}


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
    env["LARK_CLI_NO_PROXY"] = "1"
    return env


def normalize_command(args):
    if not args:
        return args
    executable = shutil.which(args[0]) or args[0]
    suffix = Path(executable).suffix.lower()
    if suffix in {".cmd", ".bat"}:
        return ["cmd", "/c", executable, *args[1:]]
    return [executable, *args[1:]]


def run_step(name, args, *, timeout=None):
    started_perf = time.perf_counter()
    started_at = now_str()
    print(f"[{name}] {' '.join(args)}")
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
    if result.stdout:
        print(result.stdout.rstrip())
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)
    return {
        "name": name,
        "started_at": started_at,
        "ended_at": now_str(),
        "returncode": result.returncode,
        "elapsed_seconds": round(time.perf_counter() - started_perf, 3),
        "stdout_tail": result.stdout[-4000:],
        "stderr_tail": result.stderr[-4000:],
        "args": args,
    }


def write_run_result(result):
    manifest_path = MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json"
    write_json(manifest_path, result)
    return manifest_path


def latest_manifest(pattern, since):
    if not MANIFEST_ROOT.exists():
        return None
    candidates = [
        path
        for path in MANIFEST_ROOT.glob(pattern)
        if path.is_file() and path.stat().st_mtime >= since
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def read_manifest_summary(path):
    if not path:
        return None
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:
        return {"error": str(exc)}
    return payload.get("summary")


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def platform_enabled(args, platform):
    return args.platform in {"all", platform}


def build_browser_preflight_command():
    return ["node", str(WEB_ACCESS_CHECK_DEPS)]


def run_browser_preflight(result, args, platform):
    if not args.browser_preflight or platform in {"xiaohongshu", "youtube"}:
        return True
    step_name = f"{platform}_browser_preflight"
    step = run_step(step_name, build_browser_preflight_command(), timeout=args.browser_preflight_timeout)
    result["steps"].append(step)
    if step["returncode"] == 0:
        return True
    result["failures"].append(
        {
            "step": step_name,
            "returncode": step["returncode"],
            "kind": "browser_preflight",
        }
    )
    if args.stop_on_error:
        result["ended_at"] = now_str()
        write_run_result(result)
        raise SystemExit(step["returncode"])
    return False


def bili_dry_run_summary(args):
    import download_bili_following_latest as bili

    config = bili.load_config()
    creators = bili.load_creators(config, args.bili_max_creators)
    existing = bili.existing_bvids(config)
    return {
        "tracked_creators": len(creators),
        "existing_bili_platform_video_ids": len(existing),
        "note": "Bili dry-run does not list remote videos; real run uses download_bili_following_latest.py.",
    }


def build_bili_command(args):
    cmd = [
        sys.executable,
        str(ROOT / "download_bili_following_latest.py"),
        "--videos-per-creator",
        str(args.bili_videos_per_creator),
        "--retries",
        str(args.bili_retries),
    ]
    if args.bili_max_creators is not None:
        cmd.extend(["--max-creators", str(args.bili_max_creators)])
    if args.bili_max_total_videos is not None:
        cmd.extend(["--max-total-videos", str(args.bili_max_total_videos)])
    if args.bili_recent_days is not None:
        cmd.extend(["--recent-days", str(args.bili_recent_days)])
    elif args.bili_only_today:
        cmd.append("--only-today")
    if args.bili_skip_comments:
        cmd.append("--skip-comments")
    return cmd


def build_douyin_download_command(args):
    cmd = [
        sys.executable,
        str(ROOT / "download_douyin_latest.py"),
        "--from-feishu",
        "--videos-per-creator",
        str(args.douyin_videos_per_creator),
        "--model",
        args.douyin_model,
        "--device",
        args.douyin_device,
        "--cdp-port",
        str(args.douyin_cdp_port),
    ]
    if args.douyin_max_creators is not None:
        cmd.extend(["--max-creators", str(args.douyin_max_creators)])
    if args.douyin_transcribe:
        cmd.append("--transcribe")
    else:
        cmd.append("--skip-transcribe")
    if args.douyin_force:
        cmd.append("--force")
    if args.dry_run:
        cmd.append("--dry-run")
    if args.no_douyin_skip_existing:
        cmd.append("--no-skip-existing-feishu")
    return cmd


def build_douyin_sync_command(args, manifest_path):
    cmd = [
        sys.executable,
        str(ROOT / "sync_douyin_to_feishu.py"),
        "--manifest",
        str(manifest_path),
    ]
    if args.include_existing_bili_creators:
        cmd.append("--include-existing-bili-creators")
    return cmd


def build_douyin_enrich_command(args):
    cmd = [
        sys.executable,
        str(ROOT / "enrich_douyin_feishu.py"),
    ]
    if args.douyin_enrich_overwrite:
        cmd.append("--overwrite")
    return cmd


def build_platform_postprocess_command(args, platform, manifest_path):
    language = args.youtube_postprocess_language if platform == "youtube" else args.postprocess_language
    cmd = [
        sys.executable,
        str(ROOT / "postprocess_platform_videos.py"),
        "--platform",
        PLATFORM_LABELS[platform],
        "--download-manifest",
        str(manifest_path),
        "--model",
        args.postprocess_model,
        "--device",
        args.postprocess_device,
        "--language",
        language,
        "--threads",
        str(args.postprocess_threads),
    ]
    if args.postprocess_max_videos is not None:
        cmd.extend(["--max-videos", str(args.postprocess_max_videos)])
    if args.postprocess_max_parts is not None:
        cmd.extend(["--max-parts", str(args.postprocess_max_parts)])
    if args.postprocess_max_duration_seconds is None:
        cmd.append("--include-long")
    else:
        cmd.extend(["--max-duration-seconds", str(args.postprocess_max_duration_seconds)])
    if args.postprocess_ignore_source_subtitles:
        cmd.append("--ignore-source-subtitles")
    if args.postprocess_audio_only:
        cmd.append("--audio-only")
    if args.postprocess_force:
        cmd.append("--force")
    if args.dry_run:
        cmd.append("--dry-run")
    return cmd


def should_postprocess(args, manifest_path, summary):
    if not args.postprocess or not manifest_path:
        return False
    if args.dry_run:
        return True
    if summary is None:
        return True
    if "downloaded" in summary:
        try:
            return int(summary.get("downloaded") or 0) > 0
        except (TypeError, ValueError):
            return False
    for key in ["downloaded", "created_video_records", "synced", "successes"]:
        try:
            if int(summary.get(key) or 0) > 0:
                return True
        except (TypeError, ValueError, AttributeError):
            continue
    return False


def run_postprocess_step(result, args, platform, manifest_path, summary):
    if not should_postprocess(args, manifest_path, summary):
        return None
    before = time.time()
    step_name = f"{platform}_postprocess"
    step = run_step(step_name, build_platform_postprocess_command(args, platform, manifest_path), timeout=None)
    result["steps"].append(step)
    manifest = latest_manifest("*-platform-postprocess.json", before)
    if manifest:
        result["manifests"][step_name] = str(manifest)
        result["summaries"][step_name] = read_manifest_summary(manifest)
    if step["returncode"] != 0:
        result["failures"].append({"step": step_name, "returncode": step["returncode"]})
        if args.stop_on_error:
            result["ended_at"] = now_str()
            write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
            raise SystemExit(step["returncode"])
    return step


def build_youtube_download_command(args):
    cmd = [
        sys.executable,
        str(ROOT / "download_youtube_latest.py"),
        "--videos-per-creator",
        str(args.youtube_videos_per_creator),
        "--recent-days",
        str(args.youtube_recent_days),
        "--retries",
        str(args.youtube_retries),
    ]
    if args.youtube_max_creators is not None:
        cmd.extend(["--max-creators", str(args.youtube_max_creators)])
    if args.youtube_max_total_videos is not None:
        cmd.extend(["--max-total-videos", str(args.youtube_max_total_videos)])
    if args.dry_run:
        cmd.append("--dry-run")
    return cmd


def build_xiaohongshu_download_command(args):
    cmd = [
        sys.executable,
        str(ROOT / "download_xiaohongshu_latest.py"),
        "--from-feishu",
        "--videos-per-creator",
        str(args.xiaohongshu_videos_per_creator),
        "--limit",
        str(args.xiaohongshu_profile_limit),
        "--skill-timeout",
        str(args.xiaohongshu_skill_timeout),
    ]
    if args.xiaohongshu_external_browser_manifest:
        cmd.extend(["--external-browser-manifest", str(args.xiaohongshu_external_browser_manifest)])
    if args.xiaohongshu_max_creators is not None:
        cmd.extend(["--max-creators", str(args.xiaohongshu_max_creators)])
    if args.xiaohongshu_max_total_videos is not None:
        cmd.extend(["--max-total-videos", str(args.xiaohongshu_max_total_videos)])
    if args.dry_run:
        cmd.append("--dry-run")
    if args.no_xiaohongshu_skip_existing:
        cmd.append("--no-skip-existing-feishu")
    if args.xiaohongshu_profile_order:
        cmd.append("--profile-order")
    return cmd


def build_xiaohongshu_sync_command(manifest_path, *, dry_run=False):
    cmd = [
        sys.executable,
        str(ROOT / "sync_xiaohongshu_to_feishu.py"),
        "--manifest",
        str(manifest_path),
    ]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def build_xiaohongshu_comments_command(args, manifest_path):
    cmd = [
        sys.executable,
        str(ROOT / "sync_xiaohongshu_comments_to_feishu.py"),
        "--manifest",
        str(manifest_path),
        "--max-videos",
        str(args.xiaohongshu_comments_max_videos),
        "--cooldown-ms",
        str(args.xiaohongshu_comments_cooldown_ms),
        "--max-scroll-rounds",
        str(args.xiaohongshu_comments_max_scroll_rounds),
        "--max-reply-rounds",
        str(args.xiaohongshu_comments_max_reply_rounds),
        "--max-comment-table-rows",
        str(args.xiaohongshu_comments_max_table_rows),
    ]
    if args.xiaohongshu_comments_no_images:
        cmd.append("--no-images")
    if args.xiaohongshu_comments_local_only:
        cmd.append("--local-only")
    return cmd


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run latest-video ingestion for Bilibili, Douyin, Xiaohongshu, and YouTube creators."
    )
    parser.add_argument(
        "--platform",
        choices=["all", "bili", "douyin", "xiaohongshu", "youtube"],
        default="all",
    )
    parser.add_argument("--dry-run", action="store_true", help="Do not write or download Bili; parse Douyin only.")
    parser.add_argument("--stop-on-error", action="store_true")
    parser.add_argument(
        "--browser-preflight",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Before the Bilibili and Douyin sections, run project-local web-access check-deps.mjs. "
            "Xiaohongshu intentionally skips this preflight and opens its single discovery tab directly."
        ),
    )
    parser.add_argument("--skip-browser-preflight", dest="browser_preflight", action="store_false", help=argparse.SUPPRESS)
    parser.add_argument("--browser-preflight-timeout", type=int, default=120)

    parser.add_argument(
        "--postprocess",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="After a platform download/sync step, run the platform-neutral transcript postprocess entrypoint. Default: off.",
    )
    parser.add_argument("--postprocess-model", default="large-v3-turbo")
    parser.add_argument("--postprocess-device", default="cuda")
    parser.add_argument("--postprocess-language", default="zh")
    parser.add_argument("--youtube-postprocess-language", default="en")
    parser.add_argument("--postprocess-threads", type=int, default=4)
    parser.add_argument("--postprocess-max-videos", type=int, default=1, help="Safety cap for one run. Use a larger value explicitly for batch jobs.")
    parser.add_argument("--postprocess-max-parts", type=int)
    parser.add_argument("--postprocess-max-duration-seconds", type=int, default=60 * 60)
    parser.add_argument("--postprocess-ignore-source-subtitles", action="store_true")
    parser.add_argument("--postprocess-audio-only", action="store_true")
    parser.add_argument("--postprocess-force", action="store_true")

    parser.add_argument("--bili-videos-per-creator", type=int, default=3)
    parser.add_argument("--bili-max-creators", type=int, default=None)
    parser.add_argument("--bili-max-total-videos", type=int, default=None)
    parser.add_argument("--bili-retries", type=int, default=1)
    parser.add_argument("--bili-only-today", action="store_true", help="Compatibility alias for --bili-recent-days 1.")
    parser.add_argument("--bili-recent-days", type=int, default=None, help="Restrict Bilibili writes to videos published in the last N days.")
    parser.add_argument("--bili-skip-comments", action="store_true")

    parser.add_argument("--douyin-videos-per-creator", type=int, default=1)
    parser.add_argument("--douyin-max-creators", type=int, default=None)
    parser.add_argument("--douyin-transcribe", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--douyin-model", default="large-v3-turbo")
    parser.add_argument("--douyin-device", default="cuda")
    parser.add_argument("--douyin-cdp-port", type=int, default=9333)
    parser.add_argument("--douyin-force", action="store_true")
    parser.add_argument("--douyin-enrich", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--douyin-enrich-overwrite", action="store_true")
    parser.add_argument("--no-douyin-skip-existing", action="store_true")
    parser.add_argument(
        "--include-existing-bili-creators",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Deprecated compatibility switch. Douyin platform accounts are included by default in the unified one-platform-row schema.",
    )

    parser.add_argument("--xiaohongshu-videos-per-creator", type=int, default=1)
    parser.add_argument("--xiaohongshu-max-creators", type=int, default=None)
    parser.add_argument("--xiaohongshu-max-total-videos", type=int, default=None)
    parser.add_argument("--xiaohongshu-profile-limit", type=int, default=3)
    parser.add_argument("--xiaohongshu-profile-order", action="store_true")
    parser.add_argument("--xiaohongshu-skill-timeout", type=int, default=600)
    parser.add_argument(
        "--xiaohongshu-external-browser-manifest",
        help="Use a Chrome plugin Xiaohongshu video manifest instead of the active xhs-video-home path.",
    )
    parser.add_argument("--no-xiaohongshu-skip-existing", action="store_true")
    parser.add_argument("--xiaohongshu-comments", action="store_true", help="After Xiaohongshu sync, fetch comments for a small bounded set.")
    parser.add_argument("--xiaohongshu-comments-local-only", action="store_true", help="Fetch Xiaohongshu comments locally without Feishu comment writes.")
    parser.add_argument("--xiaohongshu-comments-max-videos", type=int, default=1)
    parser.add_argument("--xiaohongshu-comments-cooldown-ms", type=int, default=120000)
    parser.add_argument("--xiaohongshu-comments-max-scroll-rounds", type=int, default=28)
    parser.add_argument("--xiaohongshu-comments-max-reply-rounds", type=int, default=14)
    parser.add_argument("--xiaohongshu-comments-max-table-rows", type=int, default=30)
    parser.add_argument("--xiaohongshu-comments-no-images", action="store_true")
    parser.add_argument("--youtube-videos-per-creator", type=int, default=3)
    parser.add_argument("--youtube-max-creators", type=int)
    parser.add_argument("--youtube-max-total-videos", type=int)
    parser.add_argument("--youtube-recent-days", type=int, default=7)
    parser.add_argument("--youtube-retries", type=int, default=1)
    return parser.parse_args()


def main():
    args = parse_args()
    MANIFEST_ROOT.mkdir(parents=True, exist_ok=True)
    run_started_mtime = time.time()
    result = {
        "started_at": now_str(),
        "platform": args.platform,
        "dry_run": args.dry_run,
        "steps": [],
        "manifests": {},
        "summaries": {},
        "failures": [],
        "browser_preflight": {
            "bili": bool(args.browser_preflight),
            "douyin": bool(args.browser_preflight),
            "xiaohongshu": False,
            "youtube": False,
        },
    }

    if platform_enabled(args, "bili"):
        run_browser_preflight(result, args, "bili")
        if args.dry_run:
            summary = bili_dry_run_summary(args)
            result["summaries"]["bili"] = summary
            print(json.dumps({"bili_dry_run": summary}, ensure_ascii=False, indent=2))
        else:
            before = time.time()
            step = run_step("bili_download", build_bili_command(args), timeout=None)
            result["steps"].append(step)
            manifest = latest_manifest("*-bili-latest-download.json", before)
            if manifest:
                result["manifests"]["bili_download"] = str(manifest)
                result["summaries"]["bili_download"] = read_manifest_summary(manifest)
            if step["returncode"] != 0:
                result["failures"].append({"step": "bili_download", "returncode": step["returncode"]})
                if args.stop_on_error:
                    result["ended_at"] = now_str()
                    write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                    raise SystemExit(step["returncode"])
            if step["returncode"] == 0:
                run_postprocess_step(result, args, "bili", manifest, result["summaries"].get("bili_download"))

    if platform_enabled(args, "douyin"):
        run_browser_preflight(result, args, "douyin")
        before = time.time()
        step = run_step("douyin_download", build_douyin_download_command(args), timeout=None)
        result["steps"].append(step)
        douyin_manifest = latest_manifest("*-douyin-latest-download.json", before)
        if douyin_manifest:
            result["manifests"]["douyin_download"] = str(douyin_manifest)
            douyin_summary = read_manifest_summary(douyin_manifest)
            result["summaries"]["douyin_download"] = douyin_summary
        else:
            douyin_summary = None
        if step["returncode"] != 0:
            result["failures"].append({"step": "douyin_download", "returncode": step["returncode"]})
            if args.stop_on_error:
                result["ended_at"] = now_str()
                write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                raise SystemExit(step["returncode"])
        douyin_sync_ok = args.dry_run
        if not args.dry_run and douyin_manifest and (douyin_summary or {}).get("downloaded", 0) > 0:
            sync_before = time.time()
            sync_step = run_step("douyin_feishu_sync", build_douyin_sync_command(args, douyin_manifest), timeout=None)
            result["steps"].append(sync_step)
            sync_manifest = latest_manifest("*-douyin-feishu-sync.json", sync_before)
            if sync_manifest:
                result["manifests"]["douyin_feishu_sync"] = str(sync_manifest)
                result["summaries"]["douyin_feishu_sync"] = read_manifest_summary(sync_manifest)
            if sync_step["returncode"] != 0:
                result["failures"].append({"step": "douyin_feishu_sync", "returncode": sync_step["returncode"]})
                if args.stop_on_error:
                    result["ended_at"] = now_str()
                    write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                    raise SystemExit(sync_step["returncode"])
            else:
                douyin_sync_ok = True
        if douyin_sync_ok:
            run_postprocess_step(result, args, "douyin", douyin_manifest, douyin_summary)
        if not args.dry_run and args.douyin_enrich and step["returncode"] == 0:
            enrich_before = time.time()
            enrich_step = run_step("douyin_feishu_enrich", build_douyin_enrich_command(args), timeout=None)
            result["steps"].append(enrich_step)
            enrich_manifest = latest_manifest("*-douyin-feishu-enrich.json", enrich_before)
            if enrich_manifest:
                result["manifests"]["douyin_feishu_enrich"] = str(enrich_manifest)
                result["summaries"]["douyin_feishu_enrich"] = read_manifest_summary(enrich_manifest)
            if enrich_step["returncode"] != 0:
                result["failures"].append({"step": "douyin_feishu_enrich", "returncode": enrich_step["returncode"]})
                if args.stop_on_error:
                    result["ended_at"] = now_str()
                    write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                    raise SystemExit(enrich_step["returncode"])

    if platform_enabled(args, "xiaohongshu"):
        run_browser_preflight(result, args, "xiaohongshu")
        before = time.time()
        step = run_step("xiaohongshu_download", build_xiaohongshu_download_command(args), timeout=None)
        result["steps"].append(step)
        xhs_manifest = latest_manifest("*-xiaohongshu-latest-download.json", before)
        if xhs_manifest:
            result["manifests"]["xiaohongshu_download"] = str(xhs_manifest)
            xhs_summary = read_manifest_summary(xhs_manifest)
            result["summaries"]["xiaohongshu_download"] = xhs_summary
        else:
            xhs_summary = None
        if step["returncode"] != 0:
            result["failures"].append({"step": "xiaohongshu_download", "returncode": step["returncode"]})
            if args.stop_on_error:
                result["ended_at"] = now_str()
                write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                raise SystemExit(step["returncode"])
        xhs_sync_ok = args.dry_run
        if xhs_manifest and (args.dry_run or (xhs_summary or {}).get("downloaded", 0) > 0):
            sync_before = time.time()
            sync_step = run_step(
                "xiaohongshu_feishu_sync",
                build_xiaohongshu_sync_command(xhs_manifest, dry_run=args.dry_run),
                timeout=None,
            )
            result["steps"].append(sync_step)
            sync_manifest = latest_manifest("*-xiaohongshu-feishu-sync.json", sync_before)
            if sync_manifest:
                result["manifests"]["xiaohongshu_feishu_sync"] = str(sync_manifest)
                result["summaries"]["xiaohongshu_feishu_sync"] = read_manifest_summary(sync_manifest)
            if sync_step["returncode"] != 0:
                result["failures"].append({"step": "xiaohongshu_feishu_sync", "returncode": sync_step["returncode"]})
                if args.stop_on_error:
                    result["ended_at"] = now_str()
                    write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                    raise SystemExit(sync_step["returncode"])
            else:
                xhs_sync_ok = True
        if not args.dry_run and args.xiaohongshu_comments and xhs_manifest and (xhs_summary or {}).get("downloaded", 0) > 0:
            comments_before = time.time()
            comments_step = run_step(
                "xiaohongshu_comments_sync",
                build_xiaohongshu_comments_command(args, xhs_manifest),
                timeout=None,
            )
            result["steps"].append(comments_step)
            comments_manifest = latest_manifest("*-xiaohongshu-comments-sync.json", comments_before)
            if comments_manifest:
                result["manifests"]["xiaohongshu_comments_sync"] = str(comments_manifest)
                result["summaries"]["xiaohongshu_comments_sync"] = read_manifest_summary(comments_manifest)
            if comments_step["returncode"] != 0:
                result["failures"].append({"step": "xiaohongshu_comments_sync", "returncode": comments_step["returncode"]})
                if args.stop_on_error:
                    result["ended_at"] = now_str()
                    write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                    raise SystemExit(comments_step["returncode"])
        if xhs_sync_ok:
            run_postprocess_step(result, args, "xiaohongshu", xhs_manifest, xhs_summary)

    if platform_enabled(args, "youtube"):
        before = time.time()
        step = run_step("youtube_download", build_youtube_download_command(args), timeout=None)
        result["steps"].append(step)
        youtube_manifest = latest_manifest("*-youtube-latest-download.json", before)
        if youtube_manifest:
            result["manifests"]["youtube_download"] = str(youtube_manifest)
            youtube_summary = read_manifest_summary(youtube_manifest)
            result["summaries"]["youtube_download"] = youtube_summary
        else:
            youtube_summary = None
        if step["returncode"] != 0:
            result["failures"].append({"step": "youtube_download", "returncode": step["returncode"]})
            if args.stop_on_error:
                result["ended_at"] = now_str()
                write_json(MANIFEST_ROOT / f"{ts_slug()}-all-platform-latest.json", result)
                raise SystemExit(step["returncode"])
        if step["returncode"] == 0:
            run_postprocess_step(
                result,
                args,
                "youtube",
                youtube_manifest,
                youtube_summary,
            )

    result["ended_at"] = now_str()
    result["summary"] = {
        "steps": len(result["steps"]),
        "failed_steps": len(result["failures"]),
        "dry_run": args.dry_run,
    }
    manifest_path = write_run_result(result)
    print(json.dumps({"manifest": str(manifest_path), "summary": result["summary"], "summaries": result["summaries"]}, ensure_ascii=False, indent=2))
    if result["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
