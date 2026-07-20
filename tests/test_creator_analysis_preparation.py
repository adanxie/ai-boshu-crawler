import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import prepare_creator_analysis as analysis


class CreatorAnalysisPreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.paths = analysis.ProjectPaths.from_root(self.root)
        self.paths.database.parent.mkdir(parents=True)
        self.paths.manifests.mkdir(parents=True)
        self.transcript_path = (
            self.root
            / "downloads"
            / "feishu-docs"
            / "video-new"
            / "revisions"
            / "readable.md"
        )
        self.transcript_path.parent.mkdir(parents=True)
        self.transcript_text = "# 测试口播稿\n\n这是完整的可读版口播稿证据。\n"
        self.transcript_path.write_text(self.transcript_text, encoding="utf-8")
        self.transcript_sha = hashlib.sha256(
            self.transcript_path.read_bytes()
        ).hexdigest()
        self._create_database()
        self._write_manifest("success", mtime=1_000)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _create_database(self) -> None:
        connection = sqlite3.connect(self.paths.database)
        connection.executescript(
            """
            CREATE TABLE creators_readable (
                record_id TEXT PRIMARY KEY,
                creator_name TEXT
            );
            CREATE TABLE videos_readable (
                record_id TEXT PRIMARY KEY,
                platform TEXT,
                platform_video_id TEXT,
                video_title TEXT,
                video_url TEXT,
                creator_record_id TEXT,
                published_at TEXT,
                duration_seconds INTEGER
            );
            CREATE TABLE video_transcript_mirrors_readable (
                video_record_id TEXT PRIMARY KEY,
                local_markdown_path TEXT,
                content_sha256 TEXT,
                content_bytes INTEGER,
                content_scope TEXT,
                extractor_version INTEGER,
                sync_status TEXT,
                error_message TEXT
            );
            CREATE TABLE video_metric_snapshots_readable (
                record_id TEXT PRIMARY KEY,
                video_record_id TEXT,
                snapshot_at TEXT,
                checkpoint TEXT,
                hours_since_publish REAL,
                view_count INTEGER,
                like_count INTEGER,
                comment_count INTEGER,
                favorite_count INTEGER,
                share_count INTEGER,
                coin_count INTEGER,
                danmaku_count INTEGER,
                data_source TEXT
            );
            CREATE TABLE video_comments_readable (
                record_id TEXT PRIMARY KEY,
                video_record_id TEXT,
                comment_id TEXT,
                user_name TEXT,
                comment_text TEXT,
                like_count INTEGER,
                reply_count INTEGER,
                is_high_value INTEGER,
                comment_tags_json TEXT,
                insight_notes TEXT,
                commented_at TEXT
            );
            """
        )
        connection.execute(
            "INSERT INTO creators_readable VALUES (?, ?)",
            ("creator-1", "测试博主"),
        )
        connection.executemany(
            "INSERT INTO videos_readable VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "video-new",
                    "B站",
                    "BVNEW",
                    "窗口内视频",
                    "https://example.com/new",
                    "creator-1",
                    "2026-07-20 10:00:00",
                    120,
                ),
                (
                    "video-old",
                    "B站",
                    "BVOLD",
                    "窗口外视频",
                    "https://example.com/old",
                    "creator-1",
                    "2026-07-13 17:04:59",
                    120,
                ),
            ],
        )
        relative_transcript = self.transcript_path.relative_to(self.root).as_posix()
        connection.execute(
            "INSERT INTO video_transcript_mirrors_readable VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "video-new",
                relative_transcript,
                self.transcript_sha,
                len(self.transcript_path.read_bytes()),
                "readable_transcript",
                1,
                "ok",
                "",
            ),
        )
        connection.executemany(
            "INSERT INTO video_metric_snapshots_readable VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "metric-old",
                    "video-new",
                    "2026-07-20 11:00:00",
                    "采集时刻",
                    1.0,
                    100,
                    10,
                    2,
                    3,
                    1,
                    0,
                    0,
                    "test",
                ),
                (
                    "metric-new",
                    "video-new",
                    "2026-07-20 12:00:00",
                    "采集时刻",
                    2.0,
                    200,
                    20,
                    4,
                    6,
                    2,
                    0,
                    0,
                    "test",
                ),
            ],
        )
        connection.executemany(
            "INSERT INTO video_comments_readable VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "comment-low",
                    "video-new",
                    "c1",
                    "用户甲",
                    "普通评论",
                    99,
                    0,
                    0,
                    "[]",
                    "",
                    "2026-07-20 12:00:00",
                ),
                (
                    "comment-high",
                    "video-new",
                    "c2",
                    "用户乙",
                    "高价值评论",
                    1,
                    0,
                    1,
                    "[]",
                    "",
                    "2026-07-20 12:01:00",
                ),
            ],
        )
        connection.commit()
        connection.close()

    def _write_manifest(self, status: str, *, mtime: int) -> Path:
        path = self.paths.manifests / f"{mtime}-feishu-local-pipeline.json"
        stage_status = "success" if status == "success" else "failed"
        path.write_text(
            json.dumps(
                {
                    "status": status,
                    "started_at": "2026-07-20 16:59:00",
                    "ended_at": "2026-07-20 17:05:00",
                    "stages": [
                        {
                            "name": "feishu_base_sync",
                            "status": stage_status,
                            "exit_code": 0 if status == "success" else 1,
                            "manifest_status": stage_status,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.utime(path, (mtime, mtime))
        return path

    def test_three_day_window_uses_rolling_hours_and_latest_metric(self) -> None:
        packet = analysis.collect_window_data(
            self.paths,
            "three-day",
            allow_stale_sync=True,
            now=datetime(2026, 7, 20, 18, 30),
            comments_per_video=1,
        )

        self.assertEqual(packet["status"], "ready")
        self.assertEqual(packet["window"]["start"], "2026-07-17 17:05:00")
        self.assertEqual(
            packet["window"]["semantics"],
            "以最新成功同步截止时间为终点的滚动 72 小时窗口",
        )
        self.assertEqual(packet["summary"]["videos"], 1)
        video = packet["videos"][0]
        self.assertEqual(video["video_record_id"], "video-new")
        self.assertEqual(video["current_metric_snapshot"]["view_count"], 200)
        self.assertEqual(
            video["representative_comments"][0]["comment_text"], "高价值评论"
        )

    def test_all_windows_roll_back_exact_duration_from_sync_end(self) -> None:
        expected_starts = {
            "daily": "2026-07-19 17:05:00",
            "three-day": "2026-07-17 17:05:00",
            "weekly": "2026-07-13 17:05:00",
        }

        for window, expected_start in expected_starts.items():
            with self.subTest(window=window):
                packet = analysis.collect_window_data(
                    self.paths,
                    window,
                    allow_stale_sync=True,
                    now=datetime(2026, 7, 20, 18, 30),
                )
                self.assertEqual(packet["status"], "ready")
                self.assertEqual(packet["window"]["start"], expected_start)
                self.assertEqual(packet["window"]["end"], "2026-07-20 17:05:00")

    def test_latest_failed_pipeline_manifest_is_not_bypassed(self) -> None:
        failed_manifest = self._write_manifest("failed", mtime=2_000)

        with self.assertRaisesRegex(
            analysis.AnalysisPreparationError, "最新飞书本地同步失败"
        ):
            analysis.latest_pipeline_manifest(self.paths)
        self.assertTrue(failed_manifest.is_file())

    def test_same_day_but_old_sync_is_rejected(self) -> None:
        with self.assertRaisesRegex(
            analysis.AnalysisPreparationError, "本地同步已经过期"
        ):
            analysis.collect_window_data(
                self.paths,
                "daily",
                allow_stale_sync=False,
                now=datetime(2026, 7, 20, 22, 0),
                max_sync_age_minutes=180,
            )

    def test_transcript_sha_mismatch_blocks_the_window(self) -> None:
        self.transcript_path.write_text("被篡改", encoding="utf-8")

        packet = analysis.collect_window_data(
            self.paths,
            "daily",
            allow_stale_sync=True,
            now=datetime(2026, 7, 20, 18, 0),
        )

        self.assertEqual(packet["status"], "blocked")
        self.assertEqual(len(packet["blocking_errors"]), 1)
        self.assertIn("sha mismatch", packet["blocking_errors"][0]["error"])

    def test_profile_validation_requires_matching_evidence(self) -> None:
        profile = self.paths.outputs / "profile.json"
        profile.parent.mkdir(parents=True)
        profile.write_text(
            json.dumps(
                {
                    "schema_version": analysis.PROFILE_SCHEMA,
                    "video_record_id": "video-new",
                    "transcript_sha256": self.transcript_sha,
                    "analyzed_at": "2026-07-20 18:00:00",
                    "synopsis": "准确概括",
                    "primary_topics": ["AI"],
                    "core_claims": [
                        {
                            "claim": "一个主张",
                            "evidence_quotes": ["完整的可读版口播稿证据"],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self.assertEqual(
            analysis.validate_profile(profile, "video-new", self.transcript_sha), []
        )
        errors = analysis.validate_profile(profile, "video-new", "wrong-sha")
        self.assertIn("transcript_sha256_mismatch", errors)


if __name__ == "__main__":
    unittest.main()
