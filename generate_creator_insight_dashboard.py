from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any


ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "downloads" / "feishu-base" / "feishu-base.sqlite3"
DEFAULT_OUTPUT = ROOT / "outputs" / "creator-insight-dashboard.html"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


TOPIC_DEFINITIONS = (
    {
        "id": "kimi-k3",
        "name": "Kimi K3 模型共振",
        "kicker": "MODEL RACE",
        "terms": ("kimi k3", "kimi-k3"),
        "accent": "signal-orange",
        "consensus": "多位博主从编程、前端、多模态和长任务测试 K3，共识是代际能力提升明显，已进入第一梯队讨论。",
        "tension": "评论关注点已从跑分转向价格、5 小时限额、长任务中断与本地部署成本。",
        "gap": "不要做第五条“K3 杀疯了”；缺的是同一真实项目下的成本、限额和完成率对比。",
        "action": "选一个你正在做的项目，用 K3 / Codex / Claude 各跑一次，记录中断、人工接管和总成本。",
    },
    {
        "id": "agent-execution",
        "name": "Agent 开始接管真实环境",
        "kicker": "FROM CHAT TO ACTION",
        "terms": ("豆包agent", "ai agent", "agent 系统", "agent术语", "傻妮手机", "wsl", "办公任务模式"),
        "accent": "signal-lime",
        "consensus": "话题从“模型会不会聊”转向本地文件、浏览器、长期记忆、权限和定时任务，真实可用性成为主角。",
        "tension": "观众同时担心幻觉、Bug、Token 成本、安装失败和权限过大。",
        "gap": "大部分视频展示成功 Demo，缺少连续任务的失败率、错误边界和人工接管点。",
        "action": "选一个真实文件任务，连续跑 10 次，把成功率和错误日志做成你的独家证据。",
    },
    {
        "id": "coding-workflow",
        "name": "AI 编程从模型转向工作系统",
        "kicker": "WORKFLOW LAYER",
        "terms": ("codex", "claude code", "qoder", "vibe coding", "openwiki", "ai插件", "dynamic workflow"),
        "accent": "signal-blue",
        "consensus": "博主在讨论的不再只是哪个模型更强，而是记忆、Skills、MCP、多 Agent、知识库和项目迁移能否持续。",
        "tension": "工具数量在增长，但稳定性、配置迁移、自定义模型和并行 Agent 质量仍是高频问题。",
        "gap": "最有价值的内容不是功能清单，而是展示同一项目如何在工具之间平滑交接。",
        "action": "用你当前仓库画出一条真实交接链：任务 → 记忆 → 工具 → 验证 → handoff。",
    },
    {
        "id": "creator-method",
        "name": "内容创作反思无效日更",
        "kicker": "EDITORIAL METHOD",
        "terms": ("信息密度", "自媒体", "起号", "短剧工作流", "视频发布频率", "短视频"),
        "accent": "signal-pink",
        "consensus": "“更多”不等于“更密”；没有结果的日更、听不懂后的废话解释和过度抽卡都在浪费生产力。",
        "tension": "长视频合集能否提升收藏，与短视频筛选精准人群之间仍有取舍。",
        "gap": "观众想看的是改稿前后对照：同一个复杂观点，如何变成听得懂且不降低价值的表达。",
        "action": "从你最近一条数据普通的视频中抽一句核心话，做一版“删废话+换大白话”对照。",
    },
    {
        "id": "open-source-distribution",
        "name": "开源 Skill 变成内容获客层",
        "kicker": "OPEN DISTRIBUTION",
        "terms": ("开源 skill", "开源skills", "开源项目", "开源的核心", "圈子里不直接赚钱"),
        "accent": "signal-violet",
        "consensus": "开源不只是交付行为，也可以是获客与建立信任的内容机制。",
        "tension": "核心能力是否会被复制，与开源后获得更大分发之间存在冲突。",
        "gap": "缺少开源前后的真实漏斗数据：调用、关注、咨询和付费是怎样变化的。",
        "action": "为一个你已有的 Skill 建立最小漏斗，记录发布后 7 天的调用、关注与转化。",
    },
)


VALUE_RULES = (
    {
        "match": ("信息密度", "无效日更"),
        "type": "内容方法",
        "title": "信息密度不是塞更多，是让难话一次听懂",
        "takeaway": "心智负担不来自信息多，而是核心句难懂、后面又用废话绕回来。",
        "use": "可直接用于你自己的口播改稿：先找听不懂的核心句，不是继续补解释。",
        "test": "选一条旧稿，把前 15 秒只保留“结果+一句大白话原因”。",
        "risk": "该结论来自单条编导答疑，仍需用你自己的完播和收藏数据验证。",
    },
    {
        "match": ("豆包真能干活", "豆包agent"),
        "type": "工具",
        "title": "豆包 Agent：本地文件到 PDF、网页与浏览器任务",
        "takeaway": "它的价值不在聊天，而在读本地资料、产出交付物和串起 Skills / 定时任务。",
        "use": "可用你现成的视频稿、评论和数据文件测试一次真实交付。",
        "test": "让它从一个视频目录生成选题复盘 PDF，记录事实错误、文件漏读和人工修改量。",
        "risk": "评论对幻觉、安装失败、Bug 和 Token 消耗的质疑很集中。",
    },
    {
        "match": ("qoder cli",),
        "type": "工具",
        "title": "Qoder CLI：迁移 Claude Code 工作流的候选",
        "takeaway": "值得关注的不是又一个编码工具，而是它宣称能迁移记忆、MCP、Skills、Agents 和 Hooks。",
        "use": "适合验证你最在意的“工作流不被工具锁定”。",
        "test": "复制一个小项目，只验证配置迁移、自定义模型和无人续跑三件事。",
        "risk": "视频是功能演示；评论已提出 base URL、自定义模型与阶段超时问题。",
    },
    {
        "match": ("vibe coding不要去学ai", "先用再学"),
        "type": "学习方法",
        "title": "先做出第一版，再围绕卡点学",
        "takeaway": "AI 学习的最小闭环不是记住术语，而是先做出一个可运行结果。",
        "use": "适合你的项目节奏：先验收小闭环，再学为什么。",
        "test": "为今天的一个小需求写明唯一验收结果，不先看课程，直接做第一版。",
        "risk": "先用不等于不学；安全、数据与架构边界仍要主动补齐。",
    },
    {
        "match": ("windows跑ai agent",),
        "type": "环境方法",
        "title": "Windows Agent 环境：WSL2 值得成为标准化候选",
        "takeaway": "WSL 的价值是缩小 PowerShell / Linux 命令差异，同时提供更可控的隔离和部署一致性。",
        "use": "适合你经常遇到的 Windows Agent 路径、依赖与命令兼容问题。",
        "test": "只迁移一个可重现任务，比较原生 Windows 和 WSL 的失败次数与环境修复时间。",
        "risk": "不要把 WSL 当万能答案；浏览器登录态、GPU 和文件跨盘仍要单独验证。",
    },
    {
        "match": ("openwiki",),
        "type": "系统方法",
        "title": "OpenWiki：让多个 Agent 共用同一个可更新知识库",
        "takeaway": "知识库不应只是一次向量化，而应能被 Agent 持续读写、索引和更新。",
        "use": "可与你现在的本地 SQLite + 口播稿索引思路对照。",
        "test": "先用一个项目、一个 Agent 和 20 份文档测试增量更新，不要一开始就接入所有资料。",
        "risk": "评论已在追问与 Obsidian / 相似项目的差异和后台常驻成本。",
    },
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate the local creator insight HTML dashboard.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--days", type=int, default=7)
    return parser.parse_args()


def connect_readonly(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"SQLite database not found: {resolved}")
    connection = sqlite3.connect(f"file:{resolved.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def first_sentence(value: Any, limit: int = 150) -> str:
    text = clean_text(value)
    if len(text) <= limit:
        return text
    cut = max(text.rfind("。", 0, limit), text.rfind("；", 0, limit))
    if cut < limit // 2:
        cut = limit
    return text[: cut + 1].rstrip() + "…"


def extract_markdown_url(value: Any) -> str:
    text = clean_text(value)
    match = re.match(r"^\[[^]]*\]\((https?://[^)]+)\)$", text)
    return match.group(1) if match else text


def file_uri(value: Any) -> str:
    text = clean_text(value)
    if not text:
        return ""
    path = Path(text)
    if not path.is_absolute():
        path = ROOT / path
    try:
        return path.resolve().as_uri() if path.exists() else ""
    except ValueError:
        return ""


def file_hash_matches(value: Any, expected_sha256: Any) -> bool:
    text = clean_text(value)
    expected = clean_text(expected_sha256).lower()
    if not text or not expected:
        return False
    path = Path(text)
    if not path.is_absolute():
        path = ROOT / path
    if not path.is_file():
        return False
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, TIME_FORMAT)


def compact_number(value: Any) -> str:
    if value is None:
        return "—"
    number = float(value)
    if number >= 100_000_000:
        return f"{number / 100_000_000:.1f}亿".replace(".0亿", "亿")
    if number >= 10_000:
        return f"{number / 10_000:.1f}万".replace(".0万", "万")
    return f"{int(number):,}"


def load_videos(connection: sqlite3.Connection, start: datetime, end: datetime) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        WITH comment_stats AS (
            SELECT video_record_id,
                   COUNT(*) AS comment_rows,
                   SUM(CASE WHEN is_high_value = 1 THEN 1 ELSE 0 END) AS high_value_rows,
                   SUM(COALESCE(like_count, 0)) AS comment_likes,
                   SUM(COALESCE(reply_count, 0)) AS comment_replies
            FROM video_comments_readable
            GROUP BY video_record_id
        ),
        latest_metric AS (
            SELECT *,
                   ROW_NUMBER() OVER (
                       PARTITION BY video_record_id
                       ORDER BY snapshot_at DESC, record_id DESC
                   ) AS row_number
            FROM video_metric_snapshots_readable
        )
        SELECT v.record_id, v.platform, v.video_title, v.platform_video_id,
               v.video_url, v.creator_record_id, c.creator_name, v.published_at,
               v.duration_seconds, v.content_summary, v.key_points,
               v.high_like_comment_summary, v.user_pain_points,
               v.comment_controversies, v.expandable_topics,
               v.representative_comments, v.transcript_document_url,
               v.cleaned_transcript_path, v.transcript_status,
               tm.document_url AS transcript_mirror_document_url,
               tm.local_markdown_path AS transcript_mirror_path,
               tm.content_sha256 AS transcript_mirror_sha256,
               tm.revision_id AS transcript_mirror_revision_id,
               tm.sync_status AS transcript_mirror_status,
               v.feishu_modified_at,
               COALESCE(cs.comment_rows, 0) AS comment_rows,
               COALESCE(cs.high_value_rows, 0) AS high_value_rows,
               COALESCE(cs.comment_likes, 0) AS comment_likes,
               COALESCE(cs.comment_replies, 0) AS comment_replies,
               lm.checkpoint, lm.snapshot_at, lm.view_count, lm.like_count,
               lm.comment_count, lm.favorite_count, lm.share_count
        FROM videos_readable v
        LEFT JOIN creators_readable c ON c.record_id = v.creator_record_id
        LEFT JOIN video_transcript_mirrors_readable tm ON tm.video_record_id = v.record_id
        LEFT JOIN comment_stats cs ON cs.video_record_id = v.record_id
        LEFT JOIN latest_metric lm
               ON lm.video_record_id = v.record_id AND lm.row_number = 1
        WHERE v.published_at >= ? AND v.published_at <= ?
        ORDER BY v.published_at DESC, v.record_id DESC
        """,
        (start.strftime(TIME_FORMAT), end.strftime(TIME_FORMAT)),
    ).fetchall()
    videos: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["video_url"] = extract_markdown_url(item["video_url"])
        item["transcript_document_url"] = extract_markdown_url(item["transcript_document_url"])
        mirror_is_current = (
            item.get("transcript_mirror_status") == "ok"
            and item.get("transcript_mirror_document_url")
            == item.get("transcript_document_url")
            and file_hash_matches(
                item.get("transcript_mirror_path"), item.get("transcript_mirror_sha256")
            )
        )
        if not mirror_is_current:
            item["transcript_mirror_path"] = ""
        item["transcript_mirror_url"] = file_uri(item["transcript_mirror_path"])
        item["legacy_transcript_file_url"] = file_uri(item["cleaned_transcript_path"])
        item["summary_short"] = first_sentence(item["content_summary"], 170)
        item["key_point_short"] = first_sentence(item["key_points"], 140)
        item["published_date"] = (item["published_at"] or "")[:10]
        item["view_display"] = compact_number(item["view_count"])
        item["favorite_display"] = compact_number(item["favorite_count"])
        item["metric_available"] = item["view_count"] is not None or item["like_count"] is not None
        if item["view_count"]:
            interactions = sum(
                float(item[key] or 0)
                for key in ("like_count", "comment_count", "favorite_count", "share_count")
            )
            item["interaction_rate"] = round(interactions / float(item["view_count"]) * 100, 2)
        else:
            item["interaction_rate"] = None
        videos.append(item)
    return videos


def topic_match(video: dict[str, Any], terms: tuple[str, ...]) -> bool:
    title = clean_text(video.get("video_title")).lower()
    body = " ".join(
        clean_text(video.get(key)).lower()
        for key in ("video_title", "content_summary", "key_points")
    )
    return any(term.lower() in title or term.lower() in body for term in terms)


def build_topics(videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    topics: list[dict[str, Any]] = []
    for definition in TOPIC_DEFINITIONS:
        matched = [video for video in videos if topic_match(video, definition["terms"])]
        if not matched:
            continue
        creators = sorted({video.get("creator_name") or "未标注" for video in matched})
        platforms = sorted({video.get("platform") or "未标注" for video in matched})
        views = sum(int(video.get("view_count") or 0) for video in matched)
        comments = sum(int(video.get("comment_rows") or 0) for video in matched)
        high_value = sum(int(video.get("high_value_rows") or 0) for video in matched)
        creator_count = len(creators)
        if creator_count >= 4:
            stage = "强共振"
        elif creator_count >= 2:
            stage = "多源增长"
        else:
            stage = "单点验证"
        score = (
            creator_count * 18
            + len(matched) * 8
            + min(math.log10(views + 1) * 6, 30)
            + min(math.log10(comments + 1) * 8, 25)
        )
        topics.append(
            {
                **{key: value for key, value in definition.items() if key != "terms"},
                "video_count": len(matched),
                "creator_count": creator_count,
                "creators": creators,
                "platforms": platforms,
                "comment_rows": comments,
                "high_value_rows": high_value,
                "views": views,
                "views_display": compact_number(views) if views else "覆盖不足",
                "stage": stage,
                "signal_score": round(score, 1),
                "source_videos": [
                    {
                        "title": video["video_title"],
                        "creator": video.get("creator_name") or "未标注",
                        "platform": video.get("platform") or "未标注",
                        "url": video.get("video_url") or "",
                    }
                    for video in matched[:5]
                ],
            }
        )
    topics.sort(key=lambda item: (item["signal_score"], item["creator_count"]), reverse=True)
    maximum = max((topic["signal_score"] for topic in topics), default=1)
    for topic in topics:
        topic["signal_percent"] = round(topic["signal_score"] / maximum * 100)
    return topics


def find_video(videos: list[dict[str, Any]], terms: tuple[str, ...]) -> dict[str, Any] | None:
    for video in videos:
        haystack = " ".join(
            clean_text(video.get(key)).lower()
            for key in ("video_title", "content_summary", "key_points")
        )
        if any(term.lower() in haystack for term in terms):
            return video
    return None


def build_value_cards(videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for rule in VALUE_RULES:
        video = find_video(videos, rule["match"])
        if not video:
            continue
        cards.append(
            {
                **{key: value for key, value in rule.items() if key != "match"},
                "source": {
                    "title": video["video_title"],
                    "creator": video.get("creator_name") or "未标注",
                    "platform": video.get("platform") or "未标注",
                    "url": video.get("video_url") or "",
                    "transcript_url": video.get("transcript_mirror_url")
                    or video.get("transcript_document_url")
                    or "",
                    "transcript_label": (
                        "本地镜像" if video.get("transcript_mirror_url") else "飞书原文"
                    ),
                    "summary": video.get("summary_short") or "",
                },
            }
        )
    return cards


def load_audience_signals(
    connection: sqlite3.Connection, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT vc.comment_text, vc.like_count, vc.reply_count, vc.comment_tags_json,
               vc.insight_notes, vc.user_name, v.video_title, v.video_url,
               v.platform, c.creator_name
        FROM video_comments_readable vc
        JOIN videos_readable v ON v.record_id = vc.video_record_id
        LEFT JOIN creators_readable c ON c.record_id = v.creator_record_id
        WHERE vc.is_high_value = 1
          AND v.published_at >= ? AND v.published_at <= ?
        ORDER BY (COALESCE(vc.like_count, 0) + COALESCE(vc.reply_count, 0) * 2) DESC,
                 vc.commented_at DESC
        LIMIT 8
        """,
        (start.strftime(TIME_FORMAT), end.strftime(TIME_FORMAT)),
    ).fetchall()
    return [
        {
            **dict(row),
            "video_url": extract_markdown_url(row["video_url"]),
            "comment_text": first_sentence(row["comment_text"], 180),
        }
        for row in rows
    ]


def creator_relative_performance(videos: list[dict[str, Any]]) -> None:
    by_creator: dict[str, list[float]] = {}
    for video in videos:
        if video.get("view_count") is not None:
            by_creator.setdefault(video.get("creator_name") or "", []).append(float(video["view_count"]))
    baselines = {creator: median(values) for creator, values in by_creator.items() if values}
    for video in videos:
        baseline = baselines.get(video.get("creator_name") or "")
        if baseline and video.get("view_count") is not None:
            video["relative_views"] = round(float(video["view_count"]) / baseline, 2)
        else:
            video["relative_views"] = None


def load_quality(connection: sqlite3.Connection, videos: list[dict[str, Any]]) -> dict[str, Any]:
    overall = dict(
        connection.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN video_title IS NOT NULL AND trim(video_title) <> '' THEN 1 ELSE 0 END) AS titled,
                   SUM(CASE WHEN cleaned_transcript_path IS NOT NULL AND trim(cleaned_transcript_path) <> '' THEN 1 ELSE 0 END) AS legacy_transcript_paths,
                   SUM(CASE WHEN content_summary IS NOT NULL AND trim(content_summary) <> '' THEN 1 ELSE 0 END) AS summaries,
                   SUM(CASE WHEN key_points IS NOT NULL AND trim(key_points) <> '' THEN 1 ELSE 0 END) AS key_points
            FROM videos_readable
            """
        ).fetchone()
    )
    comment_platforms = [
        dict(row)
        for row in connection.execute(
            """
            SELECT COALESCE(platform, '未标注') AS platform, COUNT(*) AS count
            FROM video_comments_readable
            GROUP BY COALESCE(platform, '未标注')
            ORDER BY count DESC
            """
        )
    ]
    sync_run = connection.execute(
        """
        SELECT ended_at, summary_json, manifest_path
        FROM sync_runs
        ORDER BY ended_at DESC
        LIMIT 1
        """
    ).fetchone()
    recent_count = len(videos)
    recent_summary_count = sum(bool(clean_text(video.get("content_summary"))) for video in videos)
    recent_mirror_count = sum(bool(video.get("transcript_mirror_url")) for video in videos)
    recent_legacy_transcript_count = sum(
        bool(clean_text(video.get("cleaned_transcript_path"))) for video in videos
    )
    recent_comment_count = sum(bool(video.get("comment_rows")) for video in videos)
    recent_metric_count = sum(bool(video.get("metric_available")) for video in videos)
    return {
        "overall": overall,
        "comment_platforms": comment_platforms,
        "latest_sync": {
            "ended_at": sync_run["ended_at"] if sync_run else "",
            "summary": json.loads(sync_run["summary_json"]) if sync_run else {},
            "manifest_path": sync_run["manifest_path"] if sync_run else "",
        },
        "recent": {
            "videos": recent_count,
            "summaries": recent_summary_count,
            "transcript_mirrors": recent_mirror_count,
            "legacy_transcript_paths": recent_legacy_transcript_count,
            "comment_linked_videos": recent_comment_count,
            "metric_linked_videos": recent_metric_count,
        },
    }


def build_data(connection: sqlite3.Connection, days: int) -> dict[str, Any]:
    latest_value = connection.execute(
        "SELECT MAX(published_at) FROM videos_readable WHERE published_at IS NOT NULL"
    ).fetchone()[0]
    if not latest_value:
        raise RuntimeError("videos_readable contains no published videos")
    period_end = parse_time(latest_value)
    period_start = (period_end - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0)
    videos = load_videos(connection, period_start, period_end)
    creator_relative_performance(videos)
    topics = build_topics(videos)
    values = build_value_cards(videos)
    audience = load_audience_signals(connection, period_start, period_end)
    quality = load_quality(connection, videos)
    platforms: dict[str, int] = {}
    for video in videos:
        platform = video.get("platform") or "未标注"
        platforms[platform] = platforms.get(platform, 0) + 1
    performance = sorted(
        [video for video in videos if video.get("metric_available")],
        key=lambda video: (video.get("view_count") or 0, video.get("favorite_count") or 0),
        reverse=True,
    )[:6]
    lead = topics[0] if topics else None
    second = topics[1] if len(topics) > 1 else None
    headline = (
        f"{lead['name']}是本周最宽信号；{second['name']}是最值得追的窄热点"
        if lead and second
        else "本周视频与评论信号已汇总"
    )
    return {
        "generated_at": datetime.now().strftime(TIME_FORMAT),
        "period": {
            "days": days,
            "start": period_start.strftime("%Y-%m-%d"),
            "end": period_end.strftime("%Y-%m-%d"),
        },
        "headline": headline,
        "subheadline": "口播稿看博主在说什么，评论看观众真正卡在哪里，指标快照只用来验证关注强度。",
        "counts": {
            "videos": len(videos),
            "creators": len({video.get("creator_name") for video in videos if video.get("creator_name")}),
            "topics": len(topics),
            "comments": sum(int(video.get("comment_rows") or 0) for video in videos),
            "high_value_comments": sum(int(video.get("high_value_rows") or 0) for video in videos),
        },
        "platforms": platforms,
        "topics": topics,
        "value_cards": values,
        "audience_signals": audience,
        "performance": performance,
        "videos": videos,
        "quality": quality,
    }


HTML_TEMPLATE = r'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light">
  <title>AI 博主内容情报台</title>
  <style>
    :root {
      --ink: #161713;
      --paper: #f1eddf;
      --paper-deep: #e4deca;
      --orange: #ff5b2e;
      --lime: #d9ff43;
      --blue: #4f7dff;
      --pink: #ff6f91;
      --violet: #9d7cff;
      --muted: #686a61;
      --line: rgba(22, 23, 19, .22);
      --shadow: 0 24px 70px rgba(39, 35, 22, .12);
      --serif: "STZhongsong", "Songti SC", "SimSun", serif;
      --sans: "Microsoft YaHei UI", "PingFang SC", sans-serif;
      --condensed: "Bahnschrift SemiCondensed", "Arial Narrow", sans-serif;
    }
    * { box-sizing: border-box; }
    html { scroll-behavior: smooth; }
    body {
      margin: 0;
      color: var(--ink);
      background:
        radial-gradient(circle at 13% 7%, rgba(217,255,67,.32), transparent 23rem),
        radial-gradient(circle at 92% 22%, rgba(255,91,46,.15), transparent 28rem),
        var(--paper);
      font-family: var(--sans);
      line-height: 1.65;
    }
    body::before {
      content: "";
      position: fixed;
      inset: 0;
      pointer-events: none;
      opacity: .28;
      background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.74' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)' opacity='.07'/%3E%3C/svg%3E");
      z-index: 20;
    }
    a { color: inherit; }
    button, input { font: inherit; }
    .dashboard-shell { min-height: 100vh; }
    .masthead {
      position: relative;
      min-height: 88vh;
      padding: 28px clamp(24px, 5vw, 78px) 72px;
      border-bottom: 1px solid var(--ink);
      display: grid;
      align-content: space-between;
      overflow: hidden;
    }
    .masthead::after {
      content: "SIGNAL / ACTION / EVIDENCE";
      position: absolute;
      right: -110px;
      top: 45%;
      rotate: 90deg;
      font: 700 12px/1 var(--condensed);
      letter-spacing: .28em;
      color: var(--muted);
    }
    .topline, .section-heading, .source-line, .meta-row, .filter-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }
    .eyebrow {
      font: 800 12px/1 var(--condensed);
      letter-spacing: .24em;
      text-transform: uppercase;
    }
    .live-mark { display: inline-flex; align-items: center; gap: 8px; }
    .live-mark::before { content:""; width: 9px; height: 9px; border-radius: 99px; background: var(--orange); box-shadow: 0 0 0 7px rgba(255,91,46,.15); }
    .hero-grid {
      display: grid;
      grid-template-columns: minmax(0, 1.55fr) minmax(280px, .45fr);
      gap: clamp(32px, 8vw, 120px);
      align-items: end;
      margin-top: 14vh;
    }
    .display-title {
      margin: 0;
      max-width: 13ch;
      font: 900 clamp(58px, 10.5vw, 152px)/.82 var(--serif);
      letter-spacing: -.075em;
    }
    .display-title .slash { color: var(--orange); font-family: var(--condensed); font-weight: 500; }
    .hero-copy { border-top: 5px solid var(--ink); padding-top: 20px; }
    .hero-copy h2 { margin: 0 0 16px; font: 800 clamp(24px, 3vw, 42px)/1.12 var(--serif); }
    .hero-copy p { margin: 0; color: var(--muted); font-size: 14px; }
    .stat-ribbon {
      display: grid;
      grid-template-columns: repeat(5, 1fr);
      gap: 1px;
      background: var(--ink);
      border: 1px solid var(--ink);
      margin-top: 68px;
    }
    .hero-stat { background: var(--paper); padding: 18px; }
    .hero-stat strong { display:block; font: 800 clamp(28px, 4vw, 52px)/1 var(--condensed); }
    .hero-stat span { display:block; margin-top:7px; color:var(--muted); font-size:12px; }
    .rail {
      position: sticky;
      top: 0;
      z-index: 10;
      display: flex;
      justify-content: center;
      gap: 3px;
      padding: 9px 14px;
      border-bottom: 1px solid var(--ink);
      background: rgba(241,237,223,.92);
      backdrop-filter: blur(18px);
    }
    .rail a { padding: 8px 14px; text-decoration:none; font-size:12px; font-weight:800; border-radius:99px; }
    .rail a:hover { background:var(--ink); color:var(--paper); }
    .section { padding: 90px clamp(24px, 5vw, 78px); border-bottom: 1px solid var(--ink); }
    .section-index { font: 700 12px/1 var(--condensed); letter-spacing:.2em; }
    .section-heading { align-items:flex-end; margin-bottom: 38px; }
    .section-heading h2 { margin:0; font: 900 clamp(38px, 5.6vw, 76px)/.96 var(--serif); letter-spacing:-.055em; }
    .section-heading p { margin:0; max-width:46ch; color:var(--muted); font-size:13px; text-align:right; }
    .topic-grid { display:grid; grid-template-columns:repeat(12,1fr); gap:16px; }
    .topic-card {
      --card-accent: var(--orange);
      grid-column: span 6;
      position:relative;
      min-height: 410px;
      padding: 26px;
      border:1px solid var(--ink);
      background: rgba(255,255,255,.22);
      box-shadow: var(--shadow);
      transition: transform .25s ease, box-shadow .25s ease;
    }
    .topic-card:nth-child(3n) { grid-column: span 7; }
    .topic-card:nth-child(3n + 1):not(:first-child) { grid-column: span 5; }
    .topic-card:hover { transform:translateY(-5px) rotate(-.15deg); box-shadow:0 30px 85px rgba(39,35,22,.18); }
    .topic-card.signal-lime { --card-accent:var(--lime); }
    .topic-card.signal-blue { --card-accent:var(--blue); }
    .topic-card.signal-pink { --card-accent:var(--pink); }
    .topic-card.signal-violet { --card-accent:var(--violet); }
    .topic-card::before { content:""; position:absolute; left:-1px; top:-1px; width:12px; height:88px; background:var(--card-accent); border:1px solid var(--ink); }
    .topic-kicker { font:800 11px/1 var(--condensed); letter-spacing:.22em; color:var(--muted); }
    .topic-card h3 { margin:24px 0 16px; max-width:12ch; font:900 clamp(28px,3vw,48px)/1.02 var(--serif); letter-spacing:-.04em; }
    .signal-track { height:8px; border:1px solid var(--ink); margin:18px 0 24px; background:var(--paper-deep); }
    .signal-fill { height:100%; background:var(--card-accent); border-right:1px solid var(--ink); }
    .topic-stats { display:flex; flex-wrap:wrap; gap:7px; margin-bottom:22px; }
    .pill { border:1px solid var(--ink); border-radius:99px; padding:4px 9px; font-size:11px; background:var(--paper); }
    .topic-copy { display:grid; grid-template-columns:1fr 1fr; gap:18px; }
    .topic-copy h4 { margin:0 0 7px; font:800 12px/1 var(--condensed); letter-spacing:.12em; }
    .topic-copy p { margin:0; color:#373930; font-size:13px; }
    .topic-action { grid-column:1/-1; border-top:1px dashed var(--line); padding-top:15px; }
    .action-band { background:var(--ink); color:var(--paper); }
    .action-band .section-heading p { color:#aaa99f; }
    .action-grid { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; }
    .action-card { position:relative; min-height:320px; padding:24px; border:1px solid rgba(241,237,223,.55); overflow:hidden; }
    .action-card::after { content:attr(data-number); position:absolute; right:-8px; bottom:-32px; color:rgba(241,237,223,.08); font:900 150px/1 var(--condensed); }
    .action-card .rank { display:inline-flex; width:38px; height:38px; align-items:center; justify-content:center; color:var(--ink); background:var(--lime); border-radius:99px; font-weight:900; }
    .action-card h3 { margin:30px 0 14px; max-width:15ch; font:800 28px/1.12 var(--serif); }
    .action-card p { margin:0; color:#c8c5b9; font-size:13px; }
    .action-card strong { display:block; margin-top:22px; color:var(--lime); font-size:13px; }
    .performance-grid { display:grid; grid-template-columns:1fr 1.2fr; gap:34px; }
    .performance-lead { position:relative; border:1px solid var(--ink); background:var(--orange); padding:28px; min-height:460px; }
    .performance-lead .big-number { margin-top:52px; font:900 clamp(70px,10vw,130px)/.8 var(--condensed); letter-spacing:-.07em; }
    .performance-lead h3 { margin:34px 0 12px; font:900 34px/1.05 var(--serif); }
    .performance-lead p { margin:0; max-width:44ch; }
    .rank-list { border-top:1px solid var(--ink); }
    .rank-item { display:grid; grid-template-columns:48px 1fr auto; gap:16px; align-items:center; padding:18px 0; border-bottom:1px solid var(--line); }
    .rank-item .num { font:900 26px/1 var(--condensed); }
    .rank-item h4 { margin:0 0 4px; font:800 16px/1.35 var(--serif); }
    .rank-item p { margin:0; color:var(--muted); font-size:11px; }
    .rank-item strong { font:800 22px/1 var(--condensed); }
    .voice-wall { columns:3; column-gap:14px; }
    .voice-card { break-inside:avoid; margin:0 0 14px; padding:20px; border:1px solid var(--ink); background:rgba(255,255,255,.26); }
    .voice-card blockquote { margin:0; font:700 17px/1.55 var(--serif); }
    .voice-card footer { margin-top:14px; padding-top:12px; border-top:1px dashed var(--line); color:var(--muted); font-size:11px; }
    .value-grid { display:grid; grid-template-columns:repeat(2,1fr); gap:16px; }
    .value-card { display:grid; grid-template-columns:120px 1fr; gap:22px; padding:24px; border:1px solid var(--ink); background:rgba(255,255,255,.2); }
    .value-type { font:900 18px/1.1 var(--serif); color:var(--orange); }
    .value-card h3 { margin:0 0 12px; font:900 26px/1.1 var(--serif); }
    .value-card p { margin:8px 0; font-size:13px; }
    .value-card .test { padding:12px; background:var(--lime); border:1px solid var(--ink); }
    .value-card .risk { color:var(--muted); font-size:11px; }
    .source-line { margin-top:16px; justify-content:flex-start; font-size:11px; }
    .source-line a { font-weight:800; text-underline-offset:3px; }
    .source-line a:hover { color:var(--orange); }
    .filter-row { margin-bottom:20px; flex-wrap:wrap; }
    .filters { display:flex; gap:7px; flex-wrap:wrap; }
    .filter-btn { border:1px solid var(--ink); background:transparent; border-radius:99px; padding:7px 14px; cursor:pointer; }
    .filter-btn.active, .filter-btn:hover { background:var(--ink); color:var(--paper); }
    .search { min-width:min(360px,100%); border:0; border-bottom:2px solid var(--ink); padding:9px 2px; background:transparent; outline:none; }
    .video-table { border-top:2px solid var(--ink); }
    .video-row { display:grid; grid-template-columns:92px minmax(260px,1.5fr) minmax(240px,1fr) 110px; gap:18px; align-items:start; padding:18px 0; border-bottom:1px solid var(--line); }
    .video-row[hidden] { display:none; }
    .video-row .date { font:700 12px/1.4 var(--condensed); }
    .video-row h3 { margin:0 0 7px; font:800 18px/1.28 var(--serif); }
    .video-row p { margin:0; color:var(--muted); font-size:12px; }
    .video-metrics { text-align:right; font-size:11px; }
    .video-metrics strong { display:block; font:800 23px/1 var(--condensed); }
    .link-row { display:flex; gap:10px; margin-top:9px; font-size:11px; font-weight:800; }
    .quality-panel { display:grid; grid-template-columns:1.1fr 1fr; border:1px solid var(--ink); }
    .quality-main { padding:28px; background:var(--paper-deep); }
    .quality-main h3 { margin:0 0 18px; font:900 34px/1.05 var(--serif); }
    .coverage-grid { display:grid; grid-template-columns:repeat(2,1fr); gap:10px; }
    .coverage-item { border-top:1px solid var(--ink); padding:12px 0; }
    .coverage-item strong { display:block; font:900 30px/1 var(--condensed); }
    .coverage-item span { color:var(--muted); font-size:11px; }
    .quality-notes { padding:28px; background:var(--ink); color:var(--paper); }
    .quality-notes h4 { margin:0 0 14px; font:800 13px/1 var(--condensed); letter-spacing:.16em; }
    .quality-notes ul { margin:0; padding-left:18px; color:#cfccbf; font-size:13px; }
    .quality-notes li + li { margin-top:10px; }
    .footer { padding:38px clamp(24px,5vw,78px); display:flex; justify-content:space-between; gap:20px; color:var(--muted); font-size:11px; }
    .reveal { opacity:0; transform:translateY(20px); transition:opacity .6s ease, transform .6s ease; }
    .reveal.visible { opacity:1; transform:none; }
    @media (max-width: 920px) {
      .masthead { min-height:auto; }
      .hero-grid, .performance-grid, .quality-panel { grid-template-columns:1fr; }
      .display-title { font-size:clamp(54px,18vw,100px); }
      .stat-ribbon { grid-template-columns:repeat(2,1fr); }
      .topic-card, .topic-card:nth-child(3n), .topic-card:nth-child(3n + 1):not(:first-child) { grid-column:1/-1; }
      .action-grid, .voice-wall, .value-grid { display:grid; grid-template-columns:1fr; columns:auto; }
      .value-card { grid-template-columns:1fr; }
      .video-row { grid-template-columns:76px 1fr; }
      .video-row > :nth-child(3), .video-row > :nth-child(4) { grid-column:2; }
      .video-metrics { text-align:left; }
      .section-heading { align-items:flex-start; flex-direction:column; }
      .section-heading p { text-align:left; }
    }
    @media print {
      body::before, .rail, .filter-row { display:none; }
      .masthead { min-height:auto; }
      .section { break-inside:avoid; }
      .reveal { opacity:1; transform:none; }
    }
  </style>
</head>
<body>
<main class="dashboard-shell">
  <header class="masthead" id="top">
    <div class="topline">
      <span class="eyebrow live-mark">LOCAL INTELLIGENCE DESK</span>
      <span class="eyebrow" id="periodTop"></span>
    </div>
    <div>
      <div class="hero-grid">
        <h1 class="display-title">内容<br>情报<span class="slash">/</span>行动</h1>
        <div class="hero-copy">
          <h2 id="headline"></h2>
          <p id="subheadline"></p>
        </div>
      </div>
      <div class="stat-ribbon" id="heroStats"></div>
    </div>
  </header>

  <nav class="rail">
    <a href="#radar">选题雷达</a><a href="#actions">本周动作</a><a href="#performance">数据表现</a><a href="#audience">观众信号</a><a href="#values">值得带走</a><a href="#evidence">原始证据</a>
  </nav>

  <section class="section" id="radar">
    <div class="section-heading"><div><span class="section-index">01 / TOPIC RADAR</span><h2>大家正在集中讲什么</h2></div><p>同一主题由多少位博主、多少条视频共同覆盖；信号强度只用于本期内部排序，不把不同平台的绝对播放量硬比较。</p></div>
    <div class="topic-grid" id="topicGrid"></div>
  </section>

  <section class="section action-band" id="actions">
    <div class="section-heading"><div><span class="section-index">02 / DO NEXT</span><h2>这周最值得做的三件事</h2></div><p>不是再读三篇摘要，而是把高信号主题变成一次自己的验证和一条有证据的内容。</p></div>
    <div class="action-grid" id="actionGrid"></div>
  </section>

  <section class="section" id="performance">
    <div class="section-heading"><div><span class="section-index">03 / PERFORMANCE</span><h2>哪些内容真的获得关注</h2></div><p>展示最近一次指标快照；不同检查点、平台与发布时间不可直接视为同口径排名。</p></div>
    <div class="performance-grid"><div class="performance-lead" id="performanceLead"></div><div class="rank-list" id="performanceList"></div></div>
  </section>

  <section class="section" id="audience">
    <div class="section-heading"><div><span class="section-index">04 / AUDIENCE VOICE</span><h2>观众真正卡在哪里</h2></div><p>优先展示本期视频下被标记为高价值、且有点赞或讨论信号的评论；目前结构化评论主要来自 B 站。</p></div>
    <div class="voice-wall" id="voiceWall"></div>
  </section>

  <section class="section" id="values">
    <div class="section-heading"><div><span class="section-index">05 / TAKEAWAYS</span><h2>不只适合拍，也值得自己用</h2></div><p>每条价值都保留来源、最小验证动作和风险边界，避免把博主演示直接当成已证实结论。</p></div>
    <div class="value-grid" id="valueGrid"></div>
  </section>

  <section class="section" id="evidence">
    <div class="section-heading"><div><span class="section-index">06 / SOURCE INDEX</span><h2>回到原始视频与口播稿</h2></div><p>可按平台或关键词筛选。本期所有摘要、观点和机会都应能回到这份来源索引。</p></div>
    <div class="filter-row"><div class="filters" id="platformFilters"></div><input class="search" id="videoSearch" type="search" placeholder="搜索标题、博主、摘要…"></div>
    <div class="video-table" id="videoTable"></div>
  </section>

  <section class="section" id="quality">
    <div class="section-heading"><div><span class="section-index">07 / DATA CONTRACT</span><h2>这份判断的数据边界</h2></div><p>缺失值保持缺失，不用旧数据或推测填充；看板只展示当前 SQLite 真正能支持的结论。</p></div>
    <div class="quality-panel" id="qualityPanel"></div>
  </section>

  <footer class="footer"><span id="generatedAt"></span><span>SQLite read-only · videos_readable + comments + metric snapshots</span></footer>
</main>
<script>
const DATA = __DASHBOARD_DATA__;
const esc = (value) => String(value ?? '').replace(/[&<>'"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[ch]));
const num = (value) => value == null ? '—' : new Intl.NumberFormat('zh-CN').format(value);
const link = (url, label) => url ? `<a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(label)}</a>` : '';

document.getElementById('periodTop').textContent = `${DATA.period.start} — ${DATA.period.end}`;
document.getElementById('headline').textContent = DATA.headline;
document.getElementById('subheadline').textContent = DATA.subheadline;
document.getElementById('generatedAt').textContent = `生成于 ${DATA.generated_at}`;

const stats = [
  [DATA.counts.videos, '本期视频'], [DATA.counts.creators, '覆盖博主'], [DATA.counts.topics, '主题信号'],
  [DATA.counts.comments, '关联评论'], [DATA.counts.high_value_comments, '高价值评论']
];
document.getElementById('heroStats').innerHTML = stats.map(([v,l]) => `<div class="hero-stat"><strong>${num(v)}</strong><span>${esc(l)}</span></div>`).join('');

document.getElementById('topicGrid').innerHTML = DATA.topics.map(topic => `
  <article class="topic-card ${esc(topic.accent)} reveal">
    <div class="topic-kicker">${esc(topic.kicker)}</div><h3>${esc(topic.name)}</h3>
    <div class="signal-track"><div class="signal-fill" style="width:${topic.signal_percent}%"></div></div>
    <div class="topic-stats"><span class="pill">${esc(topic.stage)}</span><span class="pill">${topic.creator_count} 位博主</span><span class="pill">${topic.video_count} 条视频</span><span class="pill">${topic.comment_rows} 条评论</span></div>
    <div class="topic-copy"><div><h4>共识</h4><p>${esc(topic.consensus)}</p></div><div><h4>张力</h4><p>${esc(topic.tension)}</p></div><div><h4>内容空位</h4><p>${esc(topic.gap)}</p></div><div class="topic-action"><h4>下一步</h4><p>${esc(topic.action)}</p></div></div>
  </article>`).join('');

document.getElementById('actionGrid').innerHTML = DATA.topics.slice(0,3).map((topic,index) => `
  <article class="action-card reveal" data-number="0${index+1}"><span class="rank">${index+1}</span><h3>${esc(topic.gap)}</h3><p>${esc(topic.consensus)}</p><strong>动手：${esc(topic.action)}</strong></article>`).join('');

const perf = DATA.performance;
if (perf.length) {
  const lead = perf[0];
  document.getElementById('performanceLead').innerHTML = `<span class="eyebrow">TOP OBSERVED</span><div class="big-number">${esc(lead.view_display)}</div><h3>${esc(lead.video_title)}</h3><p>${esc(lead.creator_name)} · ${esc(lead.platform)} · ${esc(lead.checkpoint || '最新快照')}<br>${esc(lead.summary_short)}</p>`;
  document.getElementById('performanceList').innerHTML = perf.slice(1).map((video,index) => `<div class="rank-item reveal"><span class="num">0${index+2}</span><div><h4>${esc(video.video_title)}</h4><p>${esc(video.creator_name)} · 收藏 ${num(video.favorite_count)} · 评论 ${num(video.comment_count)} · ${esc(video.checkpoint || '最新快照')}</p></div><strong>${esc(video.view_display)}</strong></div>`).join('');
} else {
  document.getElementById('performanceLead').innerHTML = '<h3>本期暂无可关联指标快照</h3>';
}

document.getElementById('voiceWall').innerHTML = DATA.audience_signals.map(item => `
  <article class="voice-card reveal"><blockquote>“${esc(item.comment_text)}”</blockquote><footer>${esc(item.user_name || '匿名用户')} · ${num(item.like_count)} 赞 / ${num(item.reply_count)} 回复<br>${link(item.video_url, item.video_title)}</footer></article>`).join('') || '<p>本期暂无高价值评论信号。</p>';

document.getElementById('valueGrid').innerHTML = DATA.value_cards.map(card => `
  <article class="value-card reveal"><div class="value-type">${esc(card.type)}</div><div><h3>${esc(card.title)}</h3><p><strong>带走：</strong>${esc(card.takeaway)}</p><p><strong>与你有关：</strong>${esc(card.use)}</p><p class="test"><strong>最小验证：</strong>${esc(card.test)}</p><p class="risk">边界：${esc(card.risk)}</p><div class="source-line"><span>${esc(card.source.creator)} · ${esc(card.source.platform)}</span>${link(card.source.url,'原视频')}${link(card.source.transcript_url,card.source.transcript_label)}</div></div></article>`).join('');

const platforms = ['全部', ...Object.keys(DATA.platforms)];
document.getElementById('platformFilters').innerHTML = platforms.map((platform,index) => `<button class="filter-btn ${index===0?'active':''}" data-platform="${esc(platform)}">${esc(platform)} ${platform==='全部'?DATA.videos.length:DATA.platforms[platform]}</button>`).join('');

const table = document.getElementById('videoTable');
table.innerHTML = DATA.videos.map(video => `
  <article class="video-row" data-platform="${esc(video.platform || '未标注')}" data-search="${esc([video.video_title,video.creator_name,video.summary_short].join(' ').toLowerCase())}">
    <div class="date">${esc(video.published_date)}<br>${esc(video.platform || '未标注')}</div>
    <div><h3>${esc(video.video_title)}</h3><p>${esc(video.creator_name || '未标注博主')} · ${esc(video.key_point_short || video.summary_short)}</p><div class="link-row">${link(video.video_url,'原视频')}${link(video.transcript_document_url,'飞书原文')}${link(video.transcript_mirror_url,'本地镜像')}${!video.transcript_mirror_url ? link(video.legacy_transcript_file_url,'旧本地稿') : ''}</div></div>
    <p>${esc(video.summary_short || '暂无内容摘要')}</p>
    <div class="video-metrics"><strong>${esc(video.view_display)}</strong>播放<br>评论样本 ${num(video.comment_rows)}</div>
  </article>`).join('');

let activePlatform = '全部';
const search = document.getElementById('videoSearch');
function applyFilter() {
  const query = search.value.trim().toLowerCase();
  table.querySelectorAll('.video-row').forEach(row => {
    const platformOK = activePlatform === '全部' || row.dataset.platform === activePlatform;
    const searchOK = !query || row.dataset.search.includes(query);
    row.hidden = !(platformOK && searchOK);
  });
}
document.getElementById('platformFilters').addEventListener('click', event => {
  const button = event.target.closest('button'); if (!button) return;
  activePlatform = button.dataset.platform;
  document.querySelectorAll('.filter-btn').forEach(item => item.classList.toggle('active', item === button));
  applyFilter();
});
search.addEventListener('input', applyFilter);

const q = DATA.quality, recent = q.recent, overall = q.overall;
const pct = (a,b) => b ? `${Math.round(a/b*100)}%` : '—';
document.getElementById('qualityPanel').innerHTML = `
  <div class="quality-main"><h3>数据能支撑什么，不能支撑什么</h3><div class="coverage-grid">
    <div class="coverage-item"><strong>${num(overall.total)}</strong><span>本地视频总记录</span></div>
    <div class="coverage-item"><strong>${pct(overall.titled,overall.total)}</strong><span>标题覆盖</span></div>
    <div class="coverage-item"><strong>${pct(recent.summaries,recent.videos)}</strong><span>本期摘要覆盖</span></div>
    <div class="coverage-item"><strong>${pct(recent.transcript_mirrors,recent.videos)}</strong><span>本期飞书口播稿已镜像</span></div>
    <div class="coverage-item"><strong>${recent.comment_linked_videos}/${recent.videos}</strong><span>本期有结构化评论的视频</span></div>
    <div class="coverage-item"><strong>${recent.metric_linked_videos}/${recent.videos}</strong><span>本期有指标快照的视频</span></div>
  </div></div>
  <div class="quality-notes"><h4>READ THIS BEFORE DECIDING</h4><ul>
    <li>飞书“视频口播稿”链接是权威来源；本地镜像按文档 revision 校验，旧 speech-clean.txt 只在镜像缺失时作为回看兜底。</li>
    <li>结构化评论当前主要来自 B 站；抖音和小红书的“无评论洞察”不是零关注，而是数据未覆盖。</li>
    <li>指标快照检查点不同，页面只展示观察值，不把不同平台或不同发布时间直接当同口径排行榜。</li>
    <li>主题聚类使用本地标题、摘要和关键要点的可解释关键词匹配；共识、张力与机会由本期证据人工校准。</li>
    <li>最近同步：${esc(q.latest_sync.ended_at)}；五表读取 ${num(q.latest_sync.summary.read)} 条，写入 ${num(q.latest_sync.summary.inserted)} 条。</li>
  </ul></div>`;

const observer = new IntersectionObserver(entries => entries.forEach(entry => { if (entry.isIntersecting) entry.target.classList.add('visible'); }), {threshold:.08});
document.querySelectorAll('.reveal').forEach(element => observer.observe(element));
</script>
</body>
</html>'''


def render_html(data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return HTML_TEMPLATE.replace("__DASHBOARD_DATA__", payload)


def main() -> int:
    args = parse_args()
    if args.days < 1 or args.days > 31:
        raise RuntimeError("--days must be between 1 and 31")
    db_path = args.db if args.db.is_absolute() else ROOT / args.db
    output_path = args.output if args.output.is_absolute() else ROOT / args.output
    with connect_readonly(db_path) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite integrity_check failed")
        data = build_data(connection, args.days)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_html(data), encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(output_path),
                "period": data["period"],
                "videos": data["counts"]["videos"],
                "creators": data["counts"]["creators"],
                "topics": data["counts"]["topics"],
                "value_cards": len(data["value_cards"]),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
