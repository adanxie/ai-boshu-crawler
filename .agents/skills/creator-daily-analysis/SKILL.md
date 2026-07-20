---
name: creator-daily-analysis
description: Analyze every tracked creator video published in the rolling 24-hour window ending at the latest successful Feishu local sync, using the complete mirrored readable transcript plus current metrics and representative comments, then write structured analysis JSON and render a traceable standalone HTML daily real-time signal report. Use for 每日分析, 今日热点, 今天博主讲了什么, 实时内容信号, or the scheduled 18:00 creator analysis in the AI博主爬取 project.
---

# Creator Daily Analysis

## Scope

Run only in `E:\projects\codexProjects\AI博主爬取`.

Treat the daily result as a real-time signal, not a confirmed trend. Do not run platform downloads, write Feishu, refresh the legacy HTML dashboard, or modify the local mirror database.

Read `CREATOR_ANALYSIS.md` completely before starting. It is the shared data, profile, evidence, and storage contract.

## Workflow

1. Run the deterministic preparation step from the project root:

   ```powershell
   python .\prepare_creator_analysis.py prepare --window daily
   ```

2. Require exit code `0` and packet `status=ready`. If the latest sync is stale, a transcript is missing, or a transcript SHA is wrong, stop and report the exact blocker and packet/manifest path. Never use an older successful sync or summary fields as a fallback.
3. Read the generated packet. For each video whose `profile_status` is not `ready`, read the complete `transcript_path` and write the required profile JSON to `profile_path` using `creator-video-profile/v1` from `CREATOR_ANALYSIS.md`. Never derive a profile from only the title, `内容摘要`, or `关键要点`.
4. Validate every profile:

   ```powershell
   python .\prepare_creator_analysis.py validate-profiles --packet <packet-path>
   ```

5. Read all profiles in the packet, current metric snapshots, and representative comments. Write `creator-analysis-report/v1` structured data to `outputs/creator-analysis/report-data/daily/YYYY-MM-DD-daily.json`, where the date comes from the packet window end.
6. Render the standalone HTML report:

   ```powershell
   python .\render_creator_analysis_report.py --packet <packet-path> --analysis <report-data-json> --output outputs\creator-analysis\reports\daily\YYYY-MM-DD-daily.html
   ```

7. Validate the HTML structure and coverage:

   ```powershell
   python .\prepare_creator_analysis.py validate-report --packet <packet-path> --report <report-path>
   ```

## Daily Report Contract

Use these section IDs and titles in the structured report data:

- `realtime-signals` — `实时内容信号`
- `new-ideas-tools` — `新出现的观点、工具与案例`
- `first-movers` — `率先发声与跟进关系`
- `heat-signals` — `当前热度辅助信号`
- `watchlist` — `值得继续观察`

Do not hand-author the final HTML. The renderer adds data range, sample overview, complete sample ledger, source links, transcript/profile paths, filters, charts, and interactions from the packet. Keep all human analysis in the structured JSON and cite supporting `video_record_id` values for each finding.

Use `信号` or `今日出现` for one-day findings. Do not call a topic a stable trend solely because one creator mentioned it. Separate transcript evidence from inference and name supporting video record IDs for every cross-video claim.

Metrics are single capture-time snapshots. Use them only as auxiliary current heat, include `hours_since_publish` when available, and never claim growth, decline, T+3, or T+7 performance.

## Final Reply

Report the window, video/creator counts, profile created/reused counts, report-data JSON path, final HTML path, packet path, and any concrete data limitation. If there are no videos, still write, render, and validate a zero-sample HTML report; do not pull older videos into the window.
