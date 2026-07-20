---
name: creator-three-day-analysis
description: Analyze every tracked creator video published in the latest three-local-day window after the newest successful Feishu local sync, using complete readable transcripts, reusable video profiles, current metric snapshots, and representative comments to confirm topic spread, cross-creator follow-up, heating, fading, or isolated signals. Use for 三日分析, 近三天热点, 话题扩散, or the scheduled every-three-days 18:30 analysis in the AI博主爬取 project.
---

# Creator Three-Day Analysis

## Scope

Run only in `E:\projects\codexProjects\AI博主爬取`.

Treat the result as emerging-hotspot confirmation between daily signals and the weekly trend report. Do not run platform downloads, write Feishu, refresh the legacy HTML dashboard, or modify the local mirror database.

Read `CREATOR_ANALYSIS.md` completely before starting. It is the shared data, profile, evidence, and storage contract.

## Workflow

1. Run from the project root:

   ```powershell
   python .\prepare_creator_analysis.py prepare --window three-day
   ```

2. Require exit code `0` and packet `status=ready`. Stop on stale sync, missing transcript, or SHA mismatch. Never silently exclude a video or substitute table summaries for transcript content.
3. For each missing or invalid profile, read the complete `transcript_path` and write `creator-video-profile/v1` to `profile_path`. Reuse a valid profile only when `video_record_id` and transcript SHA both match.
4. Validate all profiles:

   ```powershell
   python .\prepare_creator_analysis.py validate-profiles --packet <packet-path>
   ```

5. Read every profile, current metric snapshot, and representative comment in the packet. Write `outputs/creator-analysis/reports/three-day/YYYY-MM-DD-three-day.md` using the packet window-end date.
6. Validate report coverage:

   ```powershell
   python .\prepare_creator_analysis.py validate-report --packet <packet-path> --report <report-path>
   ```

## Three-Day Report Contract

Use these sections:

- `数据范围与完整性`
- `三日样本概览`
- `三日热点簇`
- `跨博主与跨平台扩散`
- `升温、消退与孤立信号`
- `共识与分歧`
- `当前热度辅助信号`
- `等待周报验证的判断`
- `样本清单`

Include every `video_record_id` in `样本清单`, with creator, platform, title, publish time, source link, transcript path, and profile path.

Do not equate repeated wording from one creator with cross-creator spread. A spread claim must name at least two supporting videos and their creators. Distinguish recurrence across days from multiple videos published on the same day. Mark a one-off topic as isolated rather than inflating it into a hotspot.

Metrics remain single capture-time snapshots. Use them only as current-heat context, account for `hours_since_publish` when present, and never infer a trajectory or T+3/T+7 result.

## Final Reply

Report the exact window, video/creator counts, profile created/reused counts, report path, packet path, and concrete limitations. If the window has no videos, write and validate a zero-sample report instead of widening the window.
