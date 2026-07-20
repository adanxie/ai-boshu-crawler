---
name: creator-weekly-analysis
description: Analyze every tracked creator video published in the latest seven-local-day window after the newest successful Feishu local sync, using complete readable transcripts, reusable video profiles, current metric snapshots, and representative comments to identify stable trends, consensus, divergence, saturation, audience needs, and content opportunities. Use for 每周分析, 近一周趋势, 周度内容洞察, 周报, or the scheduled Sunday 19:00 analysis in the AI博主爬取 project.
---

# Creator Weekly Analysis

## Scope

Run only in `E:\projects\codexProjects\AI博主爬取`.

Treat the result as the broadest current content-trend view. Do not run platform downloads, write Feishu, refresh the legacy HTML dashboard, or modify the local mirror database.

Read `CREATOR_ANALYSIS.md` completely before starting. It is the shared data, profile, evidence, and storage contract.

## Workflow

1. Run from the project root:

   ```powershell
   python .\prepare_creator_analysis.py prepare --window weekly
   ```

2. Require exit code `0` and packet `status=ready`. Stop on stale sync, missing transcript, or SHA mismatch. Never silently exclude a video or use table summaries in place of full transcript evidence.
3. For each missing or invalid profile, read the complete `transcript_path` and write `creator-video-profile/v1` to `profile_path`. Reuse only profiles whose video ID and transcript SHA match.
4. Validate all profiles:

   ```powershell
   python .\prepare_creator_analysis.py validate-profiles --packet <packet-path>
   ```

5. Read every profile, current metric snapshot, and representative comment. Use publish dates within the packet to examine how topics appeared and spread through the week. Write `outputs/creator-analysis/reports/weekly/YYYY-MM-DD-weekly.md` using the packet window-end date.
6. Validate report coverage:

   ```powershell
   python .\prepare_creator_analysis.py validate-report --packet <packet-path> --report <report-path>
   ```

## Weekly Report Contract

Use these sections:

- `数据范围与完整性`
- `本周样本概览`
- `稳定趋势`
- `一周内的话题演变`
- `跨博主共识与分歧`
- `重复、饱和与衰退信号`
- `观众需求与争议`
- `当前热度辅助信号`
- `可继续跟进的内容机会`
- `样本清单`

Include every `video_record_id` in `样本清单`, with creator, platform, title, publish time, source link, transcript path, and profile path.

A stable-trend claim must be supported across multiple videos, creators, or publication dates. Distinguish a genuine recurring theme from several same-creator variants. For every opportunity, identify the supporting evidence, the unmet angle, and the risk of content saturation.

Metrics remain single capture-time snapshots. Use them only as current-heat context, account for `hours_since_publish`, and never claim growth, decline, T+3, or T+7 performance. Do not rank content quality solely by raw counts from unequal observation ages.

## Final Reply

Report the exact window, video/creator counts, profile created/reused counts, report path, packet path, and concrete limitations. If the window has no videos, write and validate a zero-sample report rather than widening it.
