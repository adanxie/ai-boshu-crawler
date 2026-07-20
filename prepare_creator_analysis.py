from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


WINDOWS = {
    "daily": {"duration_hours": 24, "label": "每日"},
    "three-day": {"duration_hours": 72, "label": "三日"},
    "weekly": {"duration_hours": 168, "label": "每周"},
}
PACKET_SCHEMA = "creator-analysis-input/v1"
PROFILE_SCHEMA = "creator-video-profile/v1"
HTML_REPORT_SCHEMA = "creator-analysis-html/v1"


class AnalysisPreparationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    database: Path
    manifests: Path
    outputs: Path

    @classmethod
    def from_root(cls, root: Path) -> "ProjectPaths":
        resolved = root.resolve()
        return cls(
            root=resolved,
            database=resolved / "downloads" / "feishu-base" / "feishu-base.sqlite3",
            manifests=resolved / "downloads" / "manifests",
            outputs=resolved / "outputs" / "creator-analysis",
        )


def parse_local_timestamp(value: str) -> datetime:
    normalized = value.strip().replace("T", " ")
    if normalized.endswith("Z"):
        normalized = normalized[:-1]
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AnalysisPreparationError(f"无法解析时间：{value}") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AnalysisPreparationError(f"无法读取 JSON：{path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise AnalysisPreparationError(f"JSON 顶层必须是对象：{path}")
    return payload


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def latest_pipeline_manifest(paths: ProjectPaths) -> tuple[Path, dict[str, Any]]:
    candidates = list(paths.manifests.glob("*-feishu-local-pipeline.json"))
    if not candidates:
        raise AnalysisPreparationError(
            f"没有找到飞书本地同步 manifest：{paths.manifests}"
        )
    path = max(candidates, key=lambda item: (item.stat().st_mtime_ns, item.name))
    payload = read_json(path)
    if payload.get("status") != "success":
        raise AnalysisPreparationError(f"最新飞书本地同步失败：{path}")
    stages = payload.get("stages")
    if not isinstance(stages, list) or not stages:
        raise AnalysisPreparationError(f"同步 manifest 缺少 stages：{path}")
    failed_stages = [
        str(stage.get("name") or "unknown")
        for stage in stages
        if not isinstance(stage, dict)
        or stage.get("status") != "success"
        or stage.get("manifest_status") != "success"
        or stage.get("exit_code") != 0
    ]
    if failed_stages:
        raise AnalysisPreparationError(
            f"同步 manifest 存在失败阶段 {failed_stages}：{path}"
        )
    return path, payload


def resolve_project_file(paths: ProjectPaths, stored_path: str) -> Path:
    candidate = Path(stored_path)
    resolved = (candidate if candidate.is_absolute() else paths.root / candidate).resolve()
    try:
        resolved.relative_to(paths.root)
    except ValueError as exc:
        raise AnalysisPreparationError(f"本地文件越出项目目录：{stored_path}") from exc
    return resolved


def open_read_only_database(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise AnalysisPreparationError(f"本地数据库不存在：{path}")
    connection = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def validate_profile(path: Path, video_record_id: str, transcript_sha256: str) -> list[str]:
    errors: list[str] = []
    if not path.is_file():
        return ["profile_missing"]
    try:
        payload = read_json(path)
    except AnalysisPreparationError as exc:
        return [str(exc)]
    if payload.get("schema_version") != PROFILE_SCHEMA:
        errors.append("schema_version_invalid")
    if payload.get("video_record_id") != video_record_id:
        errors.append("video_record_id_mismatch")
    if payload.get("transcript_sha256") != transcript_sha256:
        errors.append("transcript_sha256_mismatch")
    if not str(payload.get("analyzed_at") or "").strip():
        errors.append("analyzed_at_missing")
    if not str(payload.get("synopsis") or "").strip():
        errors.append("synopsis_missing")
    topics = payload.get("primary_topics")
    if not isinstance(topics, list) or not any(str(item).strip() for item in topics):
        errors.append("primary_topics_missing")
    claims = payload.get("core_claims")
    if not isinstance(claims, list) or not claims:
        errors.append("core_claims_missing")
    else:
        for index, claim in enumerate(claims):
            if not isinstance(claim, dict) or not str(claim.get("claim") or "").strip():
                errors.append(f"core_claim_{index}_invalid")
                continue
            evidence = claim.get("evidence_quotes")
            if not isinstance(evidence, list) or not any(
                str(item).strip() for item in evidence
            ):
                errors.append(f"core_claim_{index}_evidence_missing")
    return errors


def collect_window_data(
    paths: ProjectPaths,
    window: str,
    *,
    allow_stale_sync: bool,
    now: datetime | None = None,
    comments_per_video: int = 8,
    max_sync_age_minutes: int = 180,
) -> dict[str, Any]:
    if window not in WINDOWS:
        raise AnalysisPreparationError(f"未知分析窗口：{window}")
    manifest_path, manifest = latest_pipeline_manifest(paths)
    ended_at_raw = str(manifest.get("ended_at") or "").strip()
    if not ended_at_raw:
        raise AnalysisPreparationError(f"同步 manifest 缺少 ended_at：{manifest_path}")
    sync_ended_at = parse_local_timestamp(ended_at_raw)
    current = now or datetime.now()
    sync_age_minutes = (current - sync_ended_at).total_seconds() / 60
    if not allow_stale_sync:
        if sync_ended_at.date() != current.date():
            raise AnalysisPreparationError(
                "最新飞书本地同步不是今天完成的："
                f"sync_ended_at={ended_at_raw}, manifest={manifest_path}"
            )
        if sync_age_minutes < -5:
            raise AnalysisPreparationError(
                "最新飞书本地同步时间晚于当前时间："
                f"sync_ended_at={ended_at_raw}, now={current:%Y-%m-%d %H:%M:%S}"
            )
        if sync_age_minutes > max_sync_age_minutes:
            raise AnalysisPreparationError(
                "最新飞书本地同步已经过期："
                f"age_minutes={sync_age_minutes:.1f}, "
                f"max_age_minutes={max_sync_age_minutes}, manifest={manifest_path}"
            )

    duration_hours = int(WINDOWS[window]["duration_hours"])
    window_start = sync_ended_at - timedelta(hours=duration_hours)
    window_end = sync_ended_at

    connection = open_read_only_database(paths.database)
    try:
        video_rows = connection.execute(
            """
            SELECT v.record_id,
                   v.platform,
                   v.platform_video_id,
                   v.video_title,
                   v.video_url,
                   v.creator_record_id,
                   c.creator_name,
                   v.published_at,
                   v.duration_seconds,
                   m.local_markdown_path,
                   m.content_sha256,
                   m.content_bytes,
                   m.content_scope,
                   m.extractor_version,
                   m.sync_status AS transcript_sync_status,
                   m.error_message AS transcript_error
            FROM videos_readable v
            LEFT JOIN creators_readable c ON c.record_id = v.creator_record_id
            LEFT JOIN video_transcript_mirrors_readable m
              ON m.video_record_id = v.record_id
            WHERE v.published_at >= ? AND v.published_at <= ?
            ORDER BY v.published_at, v.record_id
            """,
            (
                window_start.strftime("%Y-%m-%d %H:%M:%S"),
                window_end.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        ).fetchall()

        video_ids = [str(row["record_id"]) for row in video_rows]
        metrics_by_video: dict[str, dict[str, Any]] = {}
        comments_by_video: dict[str, list[dict[str, Any]]] = {
            video_id: [] for video_id in video_ids
        }
        if video_ids:
            placeholders = ",".join("?" for _ in video_ids)
            metric_rows = connection.execute(
                f"""
                SELECT *
                FROM video_metric_snapshots_readable
                WHERE video_record_id IN ({placeholders})
                ORDER BY video_record_id, snapshot_at DESC, record_id DESC
                """,
                video_ids,
            ).fetchall()
            for row in metric_rows:
                video_id = str(row["video_record_id"] or "")
                if video_id and video_id not in metrics_by_video:
                    metrics_by_video[video_id] = {
                        "snapshot_at": row["snapshot_at"],
                        "checkpoint": row["checkpoint"],
                        "hours_since_publish": row["hours_since_publish"],
                        "view_count": row["view_count"],
                        "like_count": row["like_count"],
                        "comment_count": row["comment_count"],
                        "favorite_count": row["favorite_count"],
                        "share_count": row["share_count"],
                        "coin_count": row["coin_count"],
                        "danmaku_count": row["danmaku_count"],
                        "data_source": row["data_source"],
                    }
            comment_rows = connection.execute(
                f"""
                SELECT video_record_id, comment_id, user_name, comment_text,
                       like_count, reply_count, is_high_value, comment_tags_json,
                       insight_notes, commented_at
                FROM video_comments_readable
                WHERE video_record_id IN ({placeholders})
                  AND trim(COALESCE(comment_text, '')) <> ''
                ORDER BY video_record_id,
                         COALESCE(is_high_value, 0) DESC,
                         COALESCE(like_count, 0) DESC,
                         commented_at DESC,
                         record_id
                """,
                video_ids,
            ).fetchall()
            for row in comment_rows:
                video_id = str(row["video_record_id"] or "")
                bucket = comments_by_video.setdefault(video_id, [])
                if len(bucket) >= comments_per_video:
                    continue
                bucket.append(
                    {
                        "comment_id": row["comment_id"],
                        "user_name": row["user_name"],
                        "comment_text": row["comment_text"],
                        "like_count": row["like_count"],
                        "reply_count": row["reply_count"],
                        "is_high_value": row["is_high_value"],
                        "comment_tags_json": row["comment_tags_json"],
                        "insight_notes": row["insight_notes"],
                        "commented_at": row["commented_at"],
                    }
                )
    finally:
        connection.close()

    blocking_errors: list[dict[str, str]] = []
    videos: list[dict[str, Any]] = []
    for row in video_rows:
        video_id = str(row["record_id"])
        stored_path = str(row["local_markdown_path"] or "").strip()
        expected_sha = str(row["content_sha256"] or "").strip().lower()
        transcript_error = ""
        resolved_transcript: Path | None = None
        if row["transcript_sync_status"] != "ok":
            transcript_error = (
                f"transcript_sync_status={row['transcript_sync_status']!r}; "
                f"error={row['transcript_error']!r}"
            )
        elif row["content_scope"] != "readable_transcript":
            transcript_error = f"content_scope={row['content_scope']!r}"
        elif not stored_path or not expected_sha:
            transcript_error = "local_markdown_path/content_sha256 missing"
        else:
            try:
                resolved_transcript = resolve_project_file(paths, stored_path)
                if not resolved_transcript.is_file():
                    transcript_error = f"transcript file missing: {resolved_transcript}"
                else:
                    actual_sha = sha256_file(resolved_transcript)
                    if actual_sha != expected_sha:
                        transcript_error = (
                            "transcript sha mismatch: "
                            f"expected={expected_sha}, actual={actual_sha}"
                        )
            except AnalysisPreparationError as exc:
                transcript_error = str(exc)
        if transcript_error:
            blocking_errors.append(
                {"video_record_id": video_id, "error": transcript_error}
            )

        profile_path = (
            paths.outputs
            / "video-profiles"
            / video_id
            / f"{expected_sha or 'missing-sha'}.json"
        )
        profile_errors = (
            validate_profile(profile_path, video_id, expected_sha)
            if expected_sha
            else ["transcript_sha256_missing"]
        )
        videos.append(
            {
                "video_record_id": video_id,
                "platform": row["platform"],
                "platform_video_id": row["platform_video_id"],
                "video_title": row["video_title"],
                "video_url": row["video_url"],
                "creator_record_id": row["creator_record_id"],
                "creator_name": row["creator_name"],
                "published_at": row["published_at"],
                "duration_seconds": row["duration_seconds"],
                "transcript_path": (
                    str(resolved_transcript) if resolved_transcript else stored_path
                ),
                "transcript_sha256": expected_sha,
                "transcript_bytes": row["content_bytes"],
                "transcript_extractor_version": row["extractor_version"],
                "profile_path": str(profile_path),
                "profile_status": "ready" if not profile_errors else "missing_or_invalid",
                "profile_errors": profile_errors,
                "current_metric_snapshot": metrics_by_video.get(video_id),
                "representative_comments": comments_by_video.get(video_id, []),
            }
        )

    platform_counts: dict[str, int] = {}
    creator_ids: set[str] = set()
    for video in videos:
        platform = str(video.get("platform") or "未知平台")
        platform_counts[platform] = platform_counts.get(platform, 0) + 1
        creator_id = str(video.get("creator_record_id") or "")
        if creator_id:
            creator_ids.add(creator_id)

    return {
        "schema_version": PACKET_SCHEMA,
        "status": "blocked" if blocking_errors else "ready",
        "generated_at": current.strftime("%Y-%m-%d %H:%M:%S"),
        "window": {
            "key": window,
            "label": WINDOWS[window]["label"],
            "days": duration_hours // 24,
            "duration_hours": duration_hours,
            "start": window_start.strftime("%Y-%m-%d %H:%M:%S"),
            "end": window_end.strftime("%Y-%m-%d %H:%M:%S"),
            "semantics": (
                f"以最新成功同步截止时间为终点的滚动 {duration_hours} 小时窗口"
            ),
        },
        "source": {
            "database": str(paths.database),
            "sync_pipeline_manifest": str(manifest_path),
            "sync_pipeline_ended_at": ended_at_raw,
            "sync_age_minutes_at_prepare": round(sync_age_minutes, 1),
        },
        "summary": {
            "videos": len(videos),
            "creators": len(creator_ids),
            "platform_counts": platform_counts,
            "profiles_ready": sum(v["profile_status"] == "ready" for v in videos),
            "profiles_missing_or_invalid": sum(
                v["profile_status"] != "ready" for v in videos
            ),
            "videos_with_current_metric_snapshot": sum(
                v["current_metric_snapshot"] is not None for v in videos
            ),
            "representative_comments": sum(
                len(v["representative_comments"]) for v in videos
            ),
        },
        "metric_usage_limit": (
            "当前只有采集时刻快照。只可作为当前热度辅助信号；"
            "不得声称上涨/下降，不得冒充 T+3/T+7，也不得按绝对值直接判定内容优劣。"
        ),
        "blocking_errors": blocking_errors,
        "videos": videos,
    }


def default_packet_path(paths: ProjectPaths, packet: dict[str, Any]) -> Path:
    ended_at = parse_local_timestamp(packet["source"]["sync_pipeline_ended_at"])
    window = packet["window"]["key"]
    return (
        paths.outputs
        / "input-packets"
        / window
        / f"{ended_at.strftime('%Y%m%d-%H%M%S')}-{window}-analysis-input.json"
    )


def prepare_command(args: argparse.Namespace, paths: ProjectPaths) -> int:
    packet = collect_window_data(
        paths,
        args.window,
        allow_stale_sync=args.allow_stale_sync,
        comments_per_video=args.comments_per_video,
        max_sync_age_minutes=args.max_sync_age_minutes,
    )
    output = Path(args.output).resolve() if args.output else default_packet_path(paths, packet)
    write_json(output, packet)
    result = {
        "status": packet["status"],
        "packet": str(output),
        "window": packet["window"],
        "summary": packet["summary"],
        "blocking_errors": packet["blocking_errors"],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if packet["status"] == "ready" else 1


def validate_profiles_command(args: argparse.Namespace) -> int:
    packet_path = Path(args.packet).resolve()
    packet = read_json(packet_path)
    if packet.get("schema_version") != PACKET_SCHEMA:
        raise AnalysisPreparationError(f"分析包 schema 不匹配：{packet_path}")
    failures: list[dict[str, Any]] = []
    videos = packet.get("videos")
    if not isinstance(videos, list):
        raise AnalysisPreparationError(f"分析包缺少 videos：{packet_path}")
    for video in videos:
        profile_path = Path(str(video.get("profile_path") or "")).resolve()
        errors = validate_profile(
            profile_path,
            str(video.get("video_record_id") or ""),
            str(video.get("transcript_sha256") or ""),
        )
        if errors:
            failures.append(
                {
                    "video_record_id": video.get("video_record_id"),
                    "profile_path": str(profile_path),
                    "errors": errors,
                }
            )
    print(
        json.dumps(
            {
                "status": "success" if not failures else "failed",
                "packet": str(packet_path),
                "profiles": len(videos),
                "failures": failures,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if not failures else 1


def validate_report_command(args: argparse.Namespace) -> int:
    packet_path = Path(args.packet).resolve()
    report_path = Path(args.report).resolve()
    packet = read_json(packet_path)
    if packet.get("schema_version") != PACKET_SCHEMA:
        raise AnalysisPreparationError(f"分析包 schema 不匹配：{packet_path}")
    if not report_path.is_file():
        raise AnalysisPreparationError(f"报告不存在：{report_path}")
    if report_path.suffix.lower() != ".html":
        raise AnalysisPreparationError(f"最终报告必须是 HTML：{report_path}")
    report = report_path.read_text(encoding="utf-8")
    report_lower = report.lower()
    if len(report.strip()) < 2_000:
        raise AnalysisPreparationError(f"报告内容过短：{report_path}")
    required_markers = [
        "<!doctype html>",
        '<html lang="zh-cn">',
        f'<meta name="creator-analysis-report-schema" content="{HTML_REPORT_SCHEMA}">',
        "<style>",
        "<script>",
    ]
    missing_markers = [marker for marker in required_markers if marker not in report_lower]
    if missing_markers:
        raise AnalysisPreparationError(
            f"HTML 报告缺少必需结构：{missing_markers}"
        )
    forbidden_external_assets = ["<script src=", '<link rel="stylesheet"']
    found_external_assets = [
        marker for marker in forbidden_external_assets if marker in report_lower
    ]
    if found_external_assets:
        raise AnalysisPreparationError(
            f"HTML 报告必须离线自包含，发现外部资源：{found_external_assets}"
        )
    missing_video_ids = [
        str(video.get("video_record_id"))
        for video in packet.get("videos", [])
        if f'data-video-record-id="{video.get("video_record_id")}"' not in report
    ]
    if missing_video_ids:
        raise AnalysisPreparationError(
            f"报告样本清单遗漏视频记录：{missing_video_ids}"
        )
    print(
        json.dumps(
            {
                "status": "success",
                "schema_version": HTML_REPORT_SCHEMA,
                "packet": str(packet_path),
                "report": str(report_path),
                "videos": len(packet.get("videos", [])),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="为每日、三日、每周 Codex 内容分析准备并校验本地数据。"
    )
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parent),
        help="项目根目录。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="生成分析输入包。")
    prepare.add_argument("--window", choices=sorted(WINDOWS), required=True)
    prepare.add_argument("--output")
    prepare.add_argument("--comments-per-video", type=int, default=8)
    prepare.add_argument(
        "--max-sync-age-minutes",
        type=int,
        default=180,
        help="最新成功同步允许的最大年龄；定时分析默认 180 分钟。",
    )
    prepare.add_argument(
        "--allow-stale-sync",
        action="store_true",
        help="仅用于历史回放或人工排错；定时任务不得使用。",
    )

    validate_profiles = subparsers.add_parser(
        "validate-profiles", help="校验分析包内的全部视频画像。"
    )
    validate_profiles.add_argument("--packet", required=True)

    validate_report = subparsers.add_parser(
        "validate-report", help="校验独立 HTML 报告结构和全部视频覆盖。"
    )
    validate_report.add_argument("--packet", required=True)
    validate_report.add_argument("--report", required=True)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    paths = ProjectPaths.from_root(Path(args.root))
    try:
        if args.command == "prepare":
            return prepare_command(args, paths)
        if args.command == "validate-profiles":
            return validate_profiles_command(args)
        if args.command == "validate-report":
            return validate_report_command(args)
        raise AnalysisPreparationError(f"未知命令：{args.command}")
    except AnalysisPreparationError as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
