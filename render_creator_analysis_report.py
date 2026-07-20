from __future__ import annotations

import argparse
import html
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


PACKET_SCHEMA = "creator-analysis-input/v1"
REPORT_DATA_SCHEMA = "creator-analysis-report/v1"
HTML_REPORT_SCHEMA = "creator-analysis-html/v1"

REQUIRED_SECTION_IDS = {
    "daily": [
        "realtime-signals",
        "new-ideas-tools",
        "first-movers",
        "heat-signals",
        "watchlist",
    ],
    "three-day": [
        "topic-clusters",
        "spread",
        "momentum",
        "consensus-divergence",
        "heat-signals",
        "weekly-watch",
    ],
    "weekly": [
        "stable-trends",
        "evolution",
        "consensus-divergence",
        "saturation",
        "audience-needs",
        "heat-signals",
        "opportunities",
    ],
}

WINDOW_DISPLAY = {
    "daily": {"eyebrow": "DAILY SIGNAL DESK", "stamp": "1D", "label": "每日"},
    "three-day": {
        "eyebrow": "THREE-DAY SIGNAL DESK",
        "stamp": "3D",
        "label": "三日",
    },
    "weekly": {"eyebrow": "WEEKLY SIGNAL DESK", "stamp": "7D", "label": "每周"},
}


class ReportRenderError(RuntimeError):
    pass


def read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReportRenderError(f"无法读取 JSON：{path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ReportRenderError(f"JSON 顶层必须是对象：{path}")
    return payload


def require_text(payload: dict[str, Any], key: str) -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise ReportRenderError(f"报告数据缺少非空字段：{key}")
    return value


def validate_report_data(
    packet: dict[str, Any], report: dict[str, Any]
) -> tuple[str, list[dict[str, Any]]]:
    if packet.get("schema_version") != PACKET_SCHEMA:
        raise ReportRenderError("输入包 schema 不匹配")
    if packet.get("status") != "ready":
        raise ReportRenderError(f"输入包尚未 ready：{packet.get('status')!r}")
    if report.get("schema_version") != REPORT_DATA_SCHEMA:
        raise ReportRenderError("报告数据 schema 不匹配")

    window_key = str(packet.get("window", {}).get("key") or "")
    if window_key not in REQUIRED_SECTION_IDS:
        raise ReportRenderError(f"未知窗口：{window_key!r}")
    if report.get("window_key") != window_key:
        raise ReportRenderError(
            f"报告窗口与输入包不一致：{report.get('window_key')!r} != {window_key!r}"
        )
    require_text(report, "title")
    require_text(report, "dek")
    require_text(report, "executive_summary")
    require_text(report, "generated_at")

    videos = packet.get("videos")
    if not isinstance(videos, list):
        raise ReportRenderError("输入包缺少 videos")
    valid_video_ids = {
        str(video.get("video_record_id") or "") for video in videos
    }

    sections = report.get("sections")
    if not isinstance(sections, list):
        raise ReportRenderError("报告数据缺少 sections 数组")
    section_ids: list[str] = []
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            raise ReportRenderError(f"sections[{index}] 必须是对象")
        section_id = str(section.get("id") or "").strip()
        if not re.fullmatch(r"[a-z0-9-]+", section_id):
            raise ReportRenderError(f"sections[{index}].id 非法：{section_id!r}")
        section_ids.append(section_id)
        require_text(section, "title")
        require_text(section, "summary")
        findings = section.get("findings")
        if not isinstance(findings, list):
            raise ReportRenderError(f"sections[{index}].findings 必须是数组")
        for finding_index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                raise ReportRenderError(
                    f"sections[{index}].findings[{finding_index}] 必须是对象"
                )
            require_text(finding, "headline")
            require_text(finding, "analysis")
            evidence_ids = finding.get("evidence_video_ids")
            if not isinstance(evidence_ids, list):
                raise ReportRenderError(
                    f"sections[{index}].findings[{finding_index}].evidence_video_ids 必须是数组"
                )
            normalized_ids = [str(item).strip() for item in evidence_ids if str(item).strip()]
            if videos and not normalized_ids:
                raise ReportRenderError(
                    f"sections[{index}].findings[{finding_index}] 缺少证据视频"
                )
            unknown_ids = sorted(set(normalized_ids) - valid_video_ids)
            if unknown_ids:
                raise ReportRenderError(
                    f"sections[{index}].findings[{finding_index}] 引用了窗口外视频：{unknown_ids}"
                )
            confidence = str(finding.get("confidence") or "watch")
            if confidence not in {"signal", "emerging", "stable", "watch", "mixed"}:
                raise ReportRenderError(
                    f"sections[{index}].findings[{finding_index}].confidence 非法：{confidence}"
                )
            tags = finding.get("tags", [])
            if not isinstance(tags, list):
                raise ReportRenderError(
                    f"sections[{index}].findings[{finding_index}].tags 必须是数组"
                )

    duplicate_ids = sorted(
        section_id for section_id, count in Counter(section_ids).items() if count > 1
    )
    if duplicate_ids:
        raise ReportRenderError(f"报告 section id 重复：{duplicate_ids}")
    missing_sections = [
        section_id
        for section_id in REQUIRED_SECTION_IDS[window_key]
        if section_id not in section_ids
    ]
    if missing_sections:
        raise ReportRenderError(f"报告缺少必需 sections：{missing_sections}")

    methodology_notes = report.get("methodology_notes", [])
    if not isinstance(methodology_notes, list):
        raise ReportRenderError("methodology_notes 必须是数组")
    return window_key, sections


def esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def markdown_url(value: Any) -> str:
    text = str(value or "").strip()
    match = re.fullmatch(r"\[[^\]]*\]\((https?://[^)]+)\)", text)
    if match:
        return match.group(1)
    return text if text.startswith(("https://", "http://")) else ""


def format_count(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return esc(value)
    if abs(number) >= 100_000_000:
        return f"{number / 100_000_000:.1f}亿"
    if abs(number) >= 10_000:
        return f"{number / 10_000:.1f}万"
    return f"{number:,}"


def render_platform_mix(platform_counts: dict[str, Any], total: int) -> str:
    if not platform_counts:
        return '<p class="empty-inline">暂无平台样本</p>'
    colors = ["#ff5d39", "#0f6b63", "#dd9d20", "#4460a8", "#8b4a62"]
    rows = []
    for index, (platform, count_value) in enumerate(
        sorted(platform_counts.items(), key=lambda item: (-int(item[1]), item[0]))
    ):
        count = int(count_value)
        percentage = 0 if total == 0 else count / total * 100
        rows.append(
            f"""
            <div class="mix-row">
              <div class="mix-label"><span>{esc(platform)}</span><strong>{count}</strong></div>
              <div class="mix-track"><span style="width:{percentage:.2f}%;background:{colors[index % len(colors)]}"></span></div>
            </div>
            """
        )
    return "".join(rows)


def render_activity(videos: list[dict[str, Any]]) -> str:
    counts = Counter(str(video.get("published_at") or "")[:10] for video in videos)
    counts.pop("", None)
    if not counts:
        return '<p class="empty-inline">暂无发布时间分布</p>'
    peak = max(counts.values())
    cells = []
    for date, count in sorted(counts.items()):
        height = 20 + (count / peak) * 78
        cells.append(
            f"""
            <div class="activity-cell" title="{esc(date)} · {count} 条">
              <span class="activity-value">{count}</span>
              <span class="activity-bar" style="height:{height:.1f}px"></span>
              <span class="activity-date">{esc(date[5:])}</span>
            </div>
            """
        )
    return "".join(cells)


def render_finding(finding: dict[str, Any], index: int) -> str:
    confidence = str(finding.get("confidence") or "watch")
    confidence_labels = {
        "signal": "实时信号",
        "emerging": "正在形成",
        "stable": "相对稳定",
        "watch": "继续观察",
        "mixed": "信号混合",
    }
    evidence_ids = [str(item) for item in finding.get("evidence_video_ids", [])]
    evidence = "".join(
        f'<a href="#sample-{esc(video_id)}" class="evidence-chip">{esc(video_id)}</a>'
        for video_id in evidence_ids
    )
    tags = "".join(
        f'<span class="tag">{esc(tag)}</span>' for tag in finding.get("tags", [])
    )
    return f"""
      <article class="finding" style="--delay:{index * 45}ms">
        <div class="finding-topline">
          <span class="confidence confidence-{esc(confidence)}">{esc(confidence_labels[confidence])}</span>
          <span class="finding-index">{index + 1:02d}</span>
        </div>
        <h3>{esc(finding.get('headline'))}</h3>
        <p>{esc(finding.get('analysis'))}</p>
        <div class="tag-row">{tags}</div>
        <div class="evidence-row"><span>证据</span>{evidence}</div>
      </article>
    """


def render_section(section: dict[str, Any], number: int) -> str:
    findings = section.get("findings", [])
    finding_html = (
        "".join(render_finding(finding, index) for index, finding in enumerate(findings))
        if findings
        else '<div class="empty-state">本窗口没有足够证据形成这一类判断。</div>'
    )
    return f"""
      <section id="section-{esc(section.get('id'))}" class="report-section">
        <div class="section-heading">
          <span class="section-number">{number:02d}</span>
          <div>
            <h2>{esc(section.get('title'))}</h2>
            <p>{esc(section.get('summary'))}</p>
          </div>
        </div>
        <div class="findings-grid">{finding_html}</div>
      </section>
    """


def metric_pills(metric: dict[str, Any] | None) -> str:
    if not metric:
        return '<span class="metric-pill muted">暂无指标快照</span>'
    items = [
        ("播放", metric.get("view_count")),
        ("点赞", metric.get("like_count")),
        ("评论", metric.get("comment_count")),
        ("收藏", metric.get("favorite_count")),
        ("分享", metric.get("share_count")),
    ]
    pills = [
        f'<span class="metric-pill"><small>{label}</small>{format_count(value)}</span>'
        for label, value in items
        if value is not None
    ]
    age = metric.get("hours_since_publish")
    if age is not None:
        try:
            age_text = f"发布后 {float(age):.1f}h"
        except (TypeError, ValueError):
            age_text = f"发布后 {age}h"
        pills.append(f'<span class="metric-pill age">{esc(age_text)}</span>')
    return "".join(pills) or '<span class="metric-pill muted">暂无指标快照</span>'


def render_comments(comments: list[dict[str, Any]]) -> str:
    if not comments:
        return '<p class="empty-inline">暂无代表评论</p>'
    return "".join(
        f"""
        <blockquote>
          <p>{esc(comment.get('comment_text'))}</p>
          <footer>{esc(comment.get('user_name') or '匿名用户')} · {format_count(comment.get('like_count'))} 赞</footer>
        </blockquote>
        """
        for comment in comments[:3]
    )


def render_sample(video: dict[str, Any]) -> str:
    video_id = str(video.get("video_record_id") or "")
    platform = str(video.get("platform") or "未知平台")
    creator = str(video.get("creator_name") or "未知博主")
    search_text = " ".join(
        [platform, creator, str(video.get("video_title") or ""), video_id]
    ).lower()
    source_url = markdown_url(video.get("video_url"))
    source_link = (
        f'<a class="source-link" href="{esc(source_url)}" target="_blank" rel="noreferrer">打开原视频 ↗</a>'
        if source_url
        else '<span class="source-link disabled">无原视频链接</span>'
    )
    transcript_path = str(video.get("transcript_path") or "")
    profile_path = str(video.get("profile_path") or "")
    return f"""
      <article id="sample-{esc(video_id)}" class="sample-card"
               data-video-record-id="{esc(video_id)}"
               data-platform="{esc(platform)}"
               data-search="{esc(search_text)}">
        <div class="sample-card-main">
          <div class="sample-kicker">
            <span class="platform-dot"></span>{esc(platform)} · {esc(creator)}
          </div>
          <h3>{esc(video.get('video_title') or '未命名视频')}</h3>
          <p class="sample-meta">{esc(video.get('published_at'))} · {esc(video_id)}</p>
          <div class="metric-row">{metric_pills(video.get('current_metric_snapshot'))}</div>
          <div class="sample-actions">
            {source_link}
            <button type="button" class="details-toggle" aria-expanded="false">查看证据与路径</button>
          </div>
        </div>
        <div class="sample-details" hidden>
          <div class="path-grid">
            <div><span>口播稿</span><code>{esc(transcript_path)}</code></div>
            <div><span>内容画像</span><code>{esc(profile_path)}</code></div>
            <div><span>口播稿 SHA</span><code>{esc(video.get('transcript_sha256'))}</code></div>
          </div>
          <div class="comment-stack">
            <h4>代表评论</h4>
            {render_comments(video.get('representative_comments') or [])}
          </div>
        </div>
      </article>
    """


def build_html(
    packet: dict[str, Any],
    report: dict[str, Any],
    *,
    packet_path: Path,
    analysis_path: Path,
) -> str:
    window_key, sections = validate_report_data(packet, report)
    display = WINDOW_DISPLAY[window_key]
    videos = packet.get("videos", [])
    summary = packet.get("summary", {})
    window = packet.get("window", {})
    platform_counts = summary.get("platform_counts") or {}
    methodology_notes = [
        str(note) for note in report.get("methodology_notes", []) if str(note).strip()
    ]
    methodology_notes.append(str(packet.get("metric_usage_limit") or ""))
    methodology_html = "".join(f"<li>{esc(note)}</li>" for note in methodology_notes)
    nav_html = "".join(
        f'<a href="#section-{esc(section.get("id"))}"><span>{index:02d}</span>{esc(section.get("title"))}</a>'
        for index, section in enumerate(sections, start=1)
    )
    section_html = "".join(
        render_section(section, index)
        for index, section in enumerate(sections, start=1)
    )
    sample_html = (
        "".join(render_sample(video) for video in videos)
        if videos
        else '<div class="empty-state large">当前窗口没有视频样本。报告不会自动扩大时间范围。</div>'
    )
    platform_buttons = "".join(
        f'<button type="button" class="filter-chip" data-platform-filter="{esc(platform)}">{esc(platform)} <span>{count}</span></button>'
        for platform, count in sorted(platform_counts.items())
    )
    generated_at = str(report.get("generated_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="creator-analysis-report-schema" content="{HTML_REPORT_SCHEMA}">
  <title>{esc(report.get('title'))}</title>
  <style>
    :root {{
      --paper: #f4f0e6;
      --paper-deep: #e8e0cf;
      --ink: #152a34;
      --ink-soft: #53636a;
      --line: rgba(21, 42, 52, .17);
      --accent: #ff5d39;
      --teal: #0f6b63;
      --gold: #dd9d20;
      --card: rgba(255, 253, 246, .76);
      --shadow: 0 24px 70px rgba(24, 38, 43, .12);
      --display: "Iowan Old Style", "Baskerville", "Noto Serif SC", "Songti SC", serif;
      --body: "Aptos", "Microsoft YaHei UI", sans-serif;
    }}
    * {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; background: var(--paper); }}
    body {{ margin: 0; color: var(--ink); background:
      linear-gradient(rgba(21,42,52,.045) 1px, transparent 1px),
      linear-gradient(90deg, rgba(21,42,52,.045) 1px, transparent 1px),
      radial-gradient(circle at 83% 4%, rgba(255,93,57,.13), transparent 31rem),
      var(--paper); background-size: 42px 42px, 42px 42px, auto, auto; font-family: var(--body); }}
    body::before {{ content:""; position:fixed; inset:0; pointer-events:none; opacity:.24; z-index:20;
      background-image:url("data:image/svg+xml,%3Csvg viewBox='0 0 180 180' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.75' numOctaves='2' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)' opacity='.13'/%3E%3C/svg%3E"); }}
    a {{ color: inherit; }} button, input {{ font: inherit; }}
    .reading-progress {{ position:fixed; top:0; left:0; height:4px; width:0; background:var(--accent); z-index:40; }}
    .masthead {{ min-height: 88vh; padding: 28px clamp(24px, 6vw, 92px) 64px; display:flex; flex-direction:column; justify-content:space-between; border-bottom:1px solid var(--line); position:relative; overflow:hidden; }}
    .masthead::after {{ content:"{esc(display['stamp'])}"; position:absolute; right:-.04em; bottom:-.21em; font:700 clamp(12rem, 31vw, 34rem)/1 var(--display); color:transparent; -webkit-text-stroke:1px rgba(21,42,52,.12); pointer-events:none; }}
    .topline {{ display:flex; align-items:center; justify-content:space-between; gap:20px; font-size:12px; letter-spacing:.18em; text-transform:uppercase; }}
    .live-mark {{ display:flex; gap:10px; align-items:center; }} .live-mark i {{ width:9px; height:9px; border-radius:50%; background:var(--accent); box-shadow:0 0 0 6px rgba(255,93,57,.12); }}
    .hero-grid {{ display:grid; grid-template-columns:minmax(0, 1.5fr) minmax(260px,.5fr); gap:clamp(28px,7vw,110px); align-items:end; position:relative; z-index:1; }}
    .eyebrow {{ color:var(--accent); font-weight:800; letter-spacing:.16em; font-size:12px; }}
    h1 {{ font:600 clamp(3.2rem, 8vw, 8.3rem)/.93 var(--display); letter-spacing:-.055em; margin:.18em 0 .25em; max-width:11ch; text-wrap:balance; }}
    .dek {{ font:400 clamp(1.05rem,2vw,1.45rem)/1.65 var(--display); color:var(--ink-soft); max-width:44rem; text-wrap:pretty; }}
    .window-card {{ border-top:3px solid var(--ink); padding-top:20px; }}
    .window-card strong {{ font:600 1.85rem/1.2 var(--display); display:block; }} .window-card span {{ color:var(--ink-soft); font-size:13px; line-height:1.7; }}
    .stat-strip {{ display:grid; grid-template-columns:repeat(4, minmax(0,1fr)); border:1px solid var(--line); background:rgba(255,253,246,.54); backdrop-filter:blur(12px); position:relative; z-index:2; }}
    .stat {{ padding:20px 22px; border-right:1px solid var(--line); }} .stat:last-child {{ border:0; }} .stat small {{ display:block; color:var(--ink-soft); margin-bottom:8px; }} .stat strong {{ font:600 2rem/1 var(--display); }}
    .report-shell {{ display:grid; grid-template-columns:280px minmax(0,1fr); max-width:1560px; margin:auto; }}
    .rail {{ position:sticky; top:0; align-self:start; height:100vh; padding:44px 28px; border-right:1px solid var(--line); display:flex; flex-direction:column; background:rgba(244,240,230,.72); backdrop-filter:blur(18px); z-index:10; }}
    .rail-title {{ font:600 1.25rem var(--display); margin-bottom:24px; }} .rail nav {{ display:flex; flex-direction:column; gap:3px; }} .rail nav a {{ display:grid; grid-template-columns:30px 1fr; gap:9px; text-decoration:none; padding:9px 8px; color:var(--ink-soft); border-left:2px solid transparent; font-size:13px; }} .rail nav a:hover {{ color:var(--ink); border-color:var(--accent); }} .rail nav span {{ color:var(--accent); font-size:10px; padding-top:3px; }}
    .rail-note {{ margin-top:auto; font-size:11px; line-height:1.65; color:var(--ink-soft); border-top:1px solid var(--line); padding-top:18px; }}
    main {{ min-width:0; padding:clamp(40px,7vw,96px); }}
    .executive {{ display:grid; grid-template-columns:minmax(0,1.1fr) minmax(290px,.9fr); gap:46px; padding-bottom:80px; border-bottom:1px solid var(--line); }}
    .executive h2, .report-section h2, .sample-explorer h2 {{ font:600 clamp(2rem,4vw,4.4rem)/1 var(--display); letter-spacing:-.04em; margin:0; }}
    .executive-copy p {{ font:400 clamp(1.2rem,2vw,1.7rem)/1.62 var(--display); margin:24px 0 0; }}
    .data-panels {{ display:grid; gap:26px; }} .data-panel {{ border-top:2px solid var(--ink); padding-top:14px; }} .data-panel h3 {{ font-size:11px; letter-spacing:.16em; text-transform:uppercase; margin:0 0 18px; }}
    .mix-row {{ margin:12px 0; }} .mix-label {{ display:flex; justify-content:space-between; font-size:12px; }} .mix-track {{ margin-top:7px; height:7px; background:var(--paper-deep); overflow:hidden; }} .mix-track span {{ display:block; height:100%; }}
    .activity {{ height:126px; display:flex; align-items:end; gap:8px; }} .activity-cell {{ flex:1; min-width:26px; height:126px; display:flex; flex-direction:column; align-items:center; justify-content:end; gap:6px; }} .activity-bar {{ width:100%; max-width:38px; background:var(--teal); border-radius:2px 2px 0 0; }} .activity-date,.activity-value {{ font-size:9px; color:var(--ink-soft); }}
    .report-section {{ padding:88px 0; border-bottom:1px solid var(--line); scroll-margin-top:30px; }}
    .section-heading {{ display:grid; grid-template-columns:52px minmax(0,1fr); gap:18px; margin-bottom:38px; }} .section-number {{ color:var(--accent); font:600 1rem var(--display); padding-top:8px; }} .section-heading p {{ max-width:760px; color:var(--ink-soft); line-height:1.75; }}
    .findings-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:18px; }}
    .finding {{ background:var(--card); border:1px solid var(--line); padding:26px; min-height:280px; box-shadow:0 10px 30px rgba(24,38,43,.045); transition:transform .25s, box-shadow .25s; animation:rise .55s both; animation-delay:var(--delay); }} .finding:hover {{ transform:translateY(-4px); box-shadow:var(--shadow); }}
    @keyframes rise {{ from {{ opacity:0; transform:translateY(18px); }} }}
    .finding-topline {{ display:flex; justify-content:space-between; align-items:center; }} .finding-index {{ font:600 2rem var(--display); color:rgba(21,42,52,.16); }} .confidence {{ font-size:10px; letter-spacing:.1em; padding:6px 9px; border:1px solid currentColor; text-transform:uppercase; }} .confidence-signal {{ color:var(--accent); }} .confidence-emerging {{ color:var(--gold); }} .confidence-stable {{ color:var(--teal); }} .confidence-mixed {{ color:#8b4a62; }} .confidence-watch {{ color:var(--ink-soft); }}
    .finding h3 {{ font:600 1.45rem/1.25 var(--display); margin:18px 0 12px; }} .finding p {{ color:var(--ink-soft); line-height:1.72; }} .tag-row,.evidence-row {{ display:flex; flex-wrap:wrap; gap:7px; margin-top:16px; align-items:center; }} .tag {{ background:var(--paper-deep); padding:5px 8px; font-size:10px; }} .evidence-row>span {{ font-size:10px; color:var(--ink-soft); margin-right:3px; }} .evidence-chip {{ font:600 10px var(--body); color:var(--teal); text-decoration:none; border-bottom:1px solid currentColor; }}
    .sample-explorer {{ padding:88px 0 30px; }} .explorer-head {{ display:flex; justify-content:space-between; gap:30px; align-items:end; margin-bottom:30px; }} .explorer-head p {{ color:var(--ink-soft); max-width:570px; }}
    .controls {{ position:sticky; top:12px; z-index:8; display:flex; flex-wrap:wrap; gap:10px; padding:12px; background:rgba(244,240,230,.86); border:1px solid var(--line); backdrop-filter:blur(16px); margin-bottom:18px; }} .search {{ flex:1; min-width:220px; border:1px solid var(--line); background:rgba(255,253,246,.86); padding:11px 14px; color:var(--ink); outline:none; }} .search:focus {{ border-color:var(--accent); }} .filter-chip {{ border:1px solid var(--line); background:transparent; padding:9px 12px; cursor:pointer; color:var(--ink); }} .filter-chip.active {{ color:#fff; background:var(--ink); }} .filter-chip span {{ opacity:.55; margin-left:4px; }}
    .sample-count {{ color:var(--ink-soft); font-size:12px; margin:12px 0; }} .samples {{ display:grid; gap:12px; }} .sample-card {{ background:rgba(255,253,246,.72); border:1px solid var(--line); scroll-margin-top:88px; }} .sample-card[hidden] {{ display:none; }} .sample-card-main {{ padding:22px 24px; }} .sample-kicker {{ font-size:11px; color:var(--ink-soft); letter-spacing:.06em; }} .platform-dot {{ display:inline-block; width:8px; height:8px; border-radius:50%; background:var(--accent); margin-right:8px; }} .sample-card h3 {{ font:600 1.35rem/1.35 var(--display); margin:10px 0; }} .sample-meta {{ font-size:11px; color:var(--ink-soft); }}
    .metric-row {{ display:flex; flex-wrap:wrap; gap:7px; margin-top:16px; }} .metric-pill {{ padding:7px 9px; border:1px solid var(--line); font-size:11px; background:rgba(244,240,230,.6); }} .metric-pill small {{ color:var(--ink-soft); margin-right:5px; }} .metric-pill.age {{ border-color:rgba(255,93,57,.4); color:var(--accent); }} .metric-pill.muted {{ color:var(--ink-soft); }}
    .sample-actions {{ display:flex; gap:16px; align-items:center; margin-top:18px; }} .source-link,.details-toggle {{ color:var(--teal); font-size:12px; font-weight:700; text-decoration:none; }} .source-link.disabled {{ color:var(--ink-soft); }} .details-toggle {{ border:0; background:none; padding:0; cursor:pointer; }} .sample-details {{ border-top:1px solid var(--line); padding:22px 24px; background:rgba(232,224,207,.36); }} .path-grid {{ display:grid; gap:10px; }} .path-grid div {{ display:grid; grid-template-columns:70px minmax(0,1fr); gap:12px; align-items:start; }} .path-grid span {{ font-size:10px; color:var(--ink-soft); }} code {{ font:10px/1.55 Consolas, monospace; overflow-wrap:anywhere; }} .comment-stack {{ margin-top:24px; }} .comment-stack h4 {{ font:600 1rem var(--display); }} blockquote {{ margin:10px 0; padding:12px 14px; border-left:3px solid var(--gold); background:rgba(255,253,246,.7); }} blockquote p {{ margin:0; font-size:12px; line-height:1.65; }} blockquote footer {{ margin-top:8px; color:var(--ink-soft); font-size:10px; }}
    .methodology {{ margin-top:88px; border:1px solid var(--line); padding:28px; background:rgba(21,42,52,.94); color:#f7f1e5; }} .methodology h2 {{ font:600 1.8rem var(--display); }} .methodology li {{ margin:10px 0; line-height:1.7; color:rgba(247,241,229,.75); }} .source-paths {{ display:grid; gap:8px; margin-top:24px; font-size:10px; color:rgba(247,241,229,.55); }}
    .empty-state {{ padding:30px; border:1px dashed var(--line); color:var(--ink-soft); }} .empty-state.large {{ min-height:180px; display:grid; place-items:center; }} .empty-inline {{ color:var(--ink-soft); font-size:12px; }}
    @media (max-width: 980px) {{ .hero-grid,.executive {{ grid-template-columns:1fr; }} .report-shell {{ grid-template-columns:1fr; }} .rail {{ position:relative; height:auto; border-right:0; border-bottom:1px solid var(--line); }} .rail nav {{ display:grid; grid-template-columns:repeat(2,1fr); }} .rail-note {{ margin-top:22px; }} .findings-grid {{ grid-template-columns:1fr; }} }}
    @media (max-width: 640px) {{ .masthead {{ min-height:auto; padding:22px 18px 40px; }} .hero-grid {{ margin-top:52px; }} h1 {{ font-size:3.25rem; }} .stat-strip {{ grid-template-columns:repeat(2,1fr); }} .stat:nth-child(2) {{ border-right:0; }} .stat:nth-child(-n+2) {{ border-bottom:1px solid var(--line); }} main {{ padding:50px 18px; }} .rail {{ padding:28px 18px; }} .rail nav {{ grid-template-columns:1fr; }} .section-heading {{ grid-template-columns:36px 1fr; }} .explorer-head {{ display:block; }} .path-grid div {{ grid-template-columns:1fr; }} }}
    @media (prefers-reduced-motion: reduce) {{ *,*::before,*::after {{ scroll-behavior:auto !important; animation:none !important; transition:none !important; }} }}
  </style>
</head>
<body>
  <div class="reading-progress" aria-hidden="true"></div>
  <header class="masthead">
    <div class="topline">
      <div class="live-mark"><i></i><span>{esc(display['eyebrow'])}</span></div>
      <span>LOCAL / TRACEABLE / {esc(generated_at)}</span>
    </div>
    <div class="hero-grid">
      <div>
        <div class="eyebrow">AI CREATOR INTELLIGENCE</div>
        <h1>{esc(report.get('title'))}</h1>
        <p class="dek">{esc(report.get('dek'))}</p>
      </div>
      <div class="window-card">
        <strong>{esc(window.get('start'))}</strong>
        <span>至</span>
        <strong>{esc(window.get('end'))}</strong>
        <span>{esc(window.get('semantics'))}</span>
      </div>
    </div>
    <div class="stat-strip">
      <div class="stat"><small>视频样本</small><strong>{int(summary.get('videos') or 0)}</strong></div>
      <div class="stat"><small>覆盖博主</small><strong>{int(summary.get('creators') or 0)}</strong></div>
      <div class="stat"><small>平台数量</small><strong>{len(platform_counts)}</strong></div>
      <div class="stat"><small>代表评论</small><strong>{int(summary.get('representative_comments') or 0)}</strong></div>
    </div>
  </header>

  <div class="report-shell">
    <aside class="rail">
      <div class="rail-title">内容雷达 / {esc(display['stamp'])}</div>
      <nav>{nav_html}<a href="#samples"><span>→</span>样本档案</a></nav>
      <div class="rail-note">指标是采集时刻快照，只作为当前热度辅助信号。所有分析判断必须回到视频 ID 和纯净口播稿证据。</div>
    </aside>

    <main>
      <section class="executive">
        <div class="executive-copy">
          <div class="eyebrow">EXECUTIVE BRIEF</div>
          <h2>窗口结论</h2>
          <p>{esc(report.get('executive_summary'))}</p>
        </div>
        <div class="data-panels">
          <div class="data-panel"><h3>平台构成</h3>{render_platform_mix(platform_counts, len(videos))}</div>
          <div class="data-panel"><h3>发布时间分布</h3><div class="activity">{render_activity(videos)}</div></div>
        </div>
      </section>

      {section_html}

      <section id="samples" class="sample-explorer">
        <div class="explorer-head">
          <div><div class="eyebrow">SOURCE LEDGER</div><h2>样本档案</h2></div>
          <p>检索博主、平台、标题或视频 ID；展开每条记录可查看指标快照、代表评论以及本地口播稿和画像路径。</p>
        </div>
        <div class="controls">
          <input class="search" type="search" placeholder="搜索博主、标题、平台或视频 ID" aria-label="搜索样本">
          <button type="button" class="filter-chip active" data-platform-filter="all">全部 <span>{len(videos)}</span></button>
          {platform_buttons}
        </div>
        <div class="sample-count" aria-live="polite">显示 {len(videos)} / {len(videos)} 条</div>
        <div class="samples">{sample_html}</div>
      </section>

      <section class="methodology">
        <h2>方法与限制</h2>
        <ul>{methodology_html}</ul>
        <div class="source-paths">
          <span>INPUT PACKET · {esc(packet_path)}</span>
          <span>ANALYSIS DATA · {esc(analysis_path)}</span>
          <span>SYNC MANIFEST · {esc(packet.get('source', {}).get('sync_pipeline_manifest'))}</span>
        </div>
      </section>
    </main>
  </div>

  <script>
    (() => {{
      const progress = document.querySelector('.reading-progress');
      const updateProgress = () => {{
        const max = document.documentElement.scrollHeight - innerHeight;
        progress.style.width = `${{max > 0 ? scrollY / max * 100 : 0}}%`;
      }};
      addEventListener('scroll', updateProgress, {{passive:true}}); updateProgress();

      const search = document.querySelector('.search');
      const chips = [...document.querySelectorAll('[data-platform-filter]')];
      const cards = [...document.querySelectorAll('.sample-card')];
      const count = document.querySelector('.sample-count');
      let platform = 'all';
      const filter = () => {{
        const query = (search.value || '').trim().toLowerCase();
        let visible = 0;
        cards.forEach(card => {{
          const matchesPlatform = platform === 'all' || card.dataset.platform === platform;
          const matchesSearch = !query || card.dataset.search.includes(query);
          card.hidden = !(matchesPlatform && matchesSearch);
          if (!card.hidden) visible += 1;
        }});
        count.textContent = `显示 ${{visible}} / ${{cards.length}} 条`;
      }};
      search.addEventListener('input', filter);
      chips.forEach(chip => chip.addEventListener('click', () => {{
        platform = chip.dataset.platformFilter;
        chips.forEach(item => item.classList.toggle('active', item === chip));
        filter();
      }}));
      document.querySelectorAll('.details-toggle').forEach(button => {{
        button.addEventListener('click', () => {{
          const details = button.closest('.sample-card').querySelector('.sample-details');
          const expanded = button.getAttribute('aria-expanded') === 'true';
          button.setAttribute('aria-expanded', String(!expanded));
          button.textContent = expanded ? '查看证据与路径' : '收起证据与路径';
          details.hidden = expanded;
        }});
      }});
    }})();
  </script>
</body>
</html>
"""


def render_report(
    packet_path: Path, analysis_path: Path, output_path: Path
) -> dict[str, Any]:
    if output_path.suffix.lower() != ".html":
        raise ReportRenderError(f"最终报告输出必须使用 .html：{output_path}")
    packet = read_json(packet_path)
    report = read_json(analysis_path)
    window_key, sections = validate_report_data(packet, report)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".tmp")
    rendered = build_html(
        packet,
        report,
        packet_path=packet_path.resolve(),
        analysis_path=analysis_path.resolve(),
    )
    temporary.write_text(rendered, encoding="utf-8")
    temporary.replace(output_path)
    return {
        "status": "success",
        "schema_version": HTML_REPORT_SCHEMA,
        "window": window_key,
        "sections": len(sections),
        "videos": len(packet.get("videos", [])),
        "output": str(output_path.resolve()),
        "bytes": output_path.stat().st_size,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="把结构化 AI 博主内容分析渲染为独立离线 HTML 报告。"
    )
    parser.add_argument("--packet", required=True, help="prepare 阶段生成的输入包 JSON。")
    parser.add_argument("--analysis", required=True, help="AI 生成的结构化报告数据 JSON。")
    parser.add_argument("--output", required=True, help="最终 HTML 报告路径。")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        result = render_report(
            Path(args.packet).resolve(),
            Path(args.analysis).resolve(),
            Path(args.output).resolve(),
        )
    except ReportRenderError as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
