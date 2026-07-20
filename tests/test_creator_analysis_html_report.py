import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import prepare_creator_analysis as preparation
import render_creator_analysis_report as renderer


class CreatorAnalysisHtmlReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.packet_path = self.root / "weekly-packet.json"
        self.analysis_path = self.root / "weekly-analysis.json"
        self.output_path = self.root / "weekly-report.html"
        self.packet = self._packet()
        self.analysis = self._analysis()
        self.packet_path.write_text(
            json.dumps(self.packet, ensure_ascii=False), encoding="utf-8"
        )
        self.analysis_path.write_text(
            json.dumps(self.analysis, ensure_ascii=False), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @staticmethod
    def _packet() -> dict:
        videos = [
            {
                "video_record_id": "video-1",
                "platform": "B站",
                "platform_video_id": "BV1",
                "video_title": "第一条 <测试> 视频",
                "video_url": "[https://example.com/1](https://example.com/1)",
                "creator_record_id": "creator-1",
                "creator_name": "博主甲",
                "published_at": "2026-07-20 10:00:00",
                "transcript_path": "E:/transcripts/video-1.md",
                "transcript_sha256": "sha-1",
                "profile_path": "E:/profiles/video-1.json",
                "current_metric_snapshot": {
                    "view_count": 12345,
                    "like_count": 321,
                    "comment_count": 45,
                    "favorite_count": 67,
                    "hours_since_publish": 6.5,
                },
                "representative_comments": [
                    {
                        "comment_text": "这个方向值得继续观察",
                        "user_name": "用户甲",
                        "like_count": 12,
                    }
                ],
            },
            {
                "video_record_id": "video-2",
                "platform": "抖音",
                "platform_video_id": "DY2",
                "video_title": "第二条视频",
                "video_url": "https://example.com/2",
                "creator_record_id": "creator-2",
                "creator_name": "博主乙",
                "published_at": "2026-07-19 16:30:00",
                "transcript_path": "E:/transcripts/video-2.md",
                "transcript_sha256": "sha-2",
                "profile_path": "E:/profiles/video-2.json",
                "current_metric_snapshot": None,
                "representative_comments": [],
            },
        ]
        return {
            "schema_version": renderer.PACKET_SCHEMA,
            "status": "ready",
            "window": {
                "key": "weekly",
                "label": "每周",
                "days": 7,
                "duration_hours": 168,
                "start": "2026-07-13 17:05:00",
                "end": "2026-07-20 17:05:00",
                "semantics": "以最新成功同步截止时间为终点的滚动 168 小时窗口",
            },
            "source": {
                "sync_pipeline_manifest": "E:/manifests/sync.json",
            },
            "summary": {
                "videos": 2,
                "creators": 2,
                "platform_counts": {"B站": 1, "抖音": 1},
                "representative_comments": 1,
            },
            "metric_usage_limit": "指标只表示采集时刻，不能推断增长趋势。",
            "videos": videos,
        }

    @staticmethod
    def _analysis() -> dict:
        titles = {
            "stable-trends": "稳定趋势",
            "evolution": "一周内的话题演变",
            "consensus-divergence": "跨博主共识与分歧",
            "saturation": "重复、饱和与衰退信号",
            "audience-needs": "观众需求与争议",
            "heat-signals": "当前热度辅助信号",
            "opportunities": "可继续跟进的内容机会",
        }
        sections = []
        for index, section_id in enumerate(renderer.REQUIRED_SECTION_IDS["weekly"]):
            sections.append(
                {
                    "id": section_id,
                    "title": titles[section_id],
                    "summary": f"第 {index + 1} 个章节的总体判断。",
                    "findings": [
                        {
                            "headline": f"发现 {index + 1}",
                            "analysis": "这是基于窗口内完整口播稿形成的测试判断。",
                            "evidence_video_ids": ["video-1", "video-2"],
                            "confidence": "stable",
                            "tags": ["测试", "趋势"],
                        }
                    ],
                }
            )
        return {
            "schema_version": renderer.REPORT_DATA_SCHEMA,
            "window_key": "weekly",
            "generated_at": "2026-07-20 19:00:00",
            "title": "本周 AI 内容雷达",
            "dek": "从完整口播稿中识别趋势、分歧和仍有空间的内容方向。",
            "executive_summary": "两个平台出现共同讨论，但样本仍需后续窗口继续验证。",
            "methodology_notes": ["这是渲染器测试数据。"],
            "sections": sections,
        }

    def test_render_creates_standalone_traceable_html(self) -> None:
        result = renderer.render_report(
            self.packet_path, self.analysis_path, self.output_path
        )

        self.assertEqual(result["status"], "success")
        document = self.output_path.read_text(encoding="utf-8")
        self.assertIn("<!doctype html>", document.lower())
        self.assertIn(
            'meta name="creator-analysis-report-schema" content="creator-analysis-html/v1"',
            document.lower(),
        )
        self.assertIn('data-video-record-id="video-1"', document)
        self.assertIn('data-video-record-id="video-2"', document)
        self.assertIn("第一条 &lt;测试&gt; 视频", document)
        self.assertNotIn("<script src=", document.lower())
        self.assertNotIn('<link rel="stylesheet"', document.lower())

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = preparation.validate_report_command(
                argparse.Namespace(
                    packet=str(self.packet_path), report=str(self.output_path)
                )
            )
        self.assertEqual(exit_code, 0)
        self.assertIn('"schema_version": "creator-analysis-html/v1"', output.getvalue())

    def test_unknown_evidence_video_fails_fast(self) -> None:
        self.analysis["sections"][0]["findings"][0]["evidence_video_ids"] = [
            "outside-window"
        ]

        with self.assertRaisesRegex(renderer.ReportRenderError, "窗口外视频"):
            renderer.validate_report_data(self.packet, self.analysis)

    def test_missing_required_section_fails_fast(self) -> None:
        self.analysis["sections"] = self.analysis["sections"][:-1]

        with self.assertRaisesRegex(renderer.ReportRenderError, "缺少必需 sections"):
            renderer.validate_report_data(self.packet, self.analysis)


if __name__ == "__main__":
    unittest.main()
