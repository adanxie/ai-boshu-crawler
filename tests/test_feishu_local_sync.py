import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import sync_feishu_base_to_local as sync


class FeishuLocalSyncTests(unittest.TestCase):
    def test_sync_scope_includes_video_and_excludes_unneeded_tables(self):
        self.assertEqual(
            [spec.config_key for spec in sync.TABLES],
            ["creators", "videos", "favorites", "video_comments", "video_metric_snapshots"],
        )

    def test_videos_readable_exposes_dashboard_columns_and_keeps_raw_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sync.connect_db(Path(temp_dir) / "mirror.sqlite3")
            sync.ensure_schema(connection)
            connection.execute(
                """
                INSERT INTO videos (
                    record_id, fields_json, payload_hash, modified_at, first_seen_at, last_synced_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "rec_video",
                    sync.canonical_fields(
                        {
                            "视频标题": "Agent 真实实测",
                            "平台": ["B站"],
                            "平台视频ID": "BV1VIDEO",
                            "视频链接": "[video](https://example.com/video)",
                            "关联博主": [{"id": "rec_creator"}],
                            "发布时间": "2026-07-19 10:00:00",
                            "内容摘要": "从真实任务验证 Agent 能力",
                            "关键要点": "不只看演示",
                            "用户痛点": "稳定性不足",
                            "可延展选题": "连续一周实测",
                            "清洗文案路径": "downloads/example/speech-clean.txt",
                            "转写状态": ["已转写"],
                            "指标快照": [{"id": "rec_snapshot"}],
                        }
                    ),
                    "hash",
                    "2026-07-19 12:00:00",
                    "2026-07-19 12:01:00",
                    "2026-07-19 12:01:00",
                ),
            )
            row = connection.execute(
                """
                SELECT video_title, platform, platform_video_id, creator_record_id,
                       content_summary, key_points, user_pain_points, expandable_topics,
                       cleaned_transcript_path, transcript_status,
                       related_metric_snapshot_count, fields_json
                FROM videos_readable
                """
            ).fetchone()
            self.assertEqual(row["video_title"], "Agent 真实实测")
            self.assertEqual(row["platform"], "B站")
            self.assertEqual(row["platform_video_id"], "BV1VIDEO")
            self.assertEqual(row["creator_record_id"], "rec_creator")
            self.assertEqual(row["content_summary"], "从真实任务验证 Agent 能力")
            self.assertEqual(row["transcript_status"], "已转写")
            self.assertEqual(row["related_metric_snapshot_count"], 1)
            self.assertEqual(json.loads(row["fields_json"])["平台视频ID"], "BV1VIDEO")
            connection.close()

    def test_readable_views_expose_business_columns_and_keep_raw_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sync.connect_db(Path(temp_dir) / "mirror.sqlite3")
            sync.ensure_schema(connection)
            connection.execute(
                """
                INSERT INTO video_comments (
                    record_id, fields_json, payload_hash, modified_at, first_seen_at, last_synced_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "rec_comment",
                    sync.canonical_fields(
                        {
                            "\u8bc4\u8bbaID": "comment-1",
                            "\u5e73\u53f0": ["B\u7ad9"],
                            "\u5e73\u53f0\u89c6\u9891ID": "BV1TEST",
                            "\u5173\u8054\u89c6\u9891": [{"id": "rec_video"}],
                            "\u8bc4\u8bba\u5185\u5bb9": "\u8fd9\u662f\u4e00\u6761\u53ef\u8bfb\u8bc4\u8bba",
                            "\u70b9\u8d5e\u6570": 12,
                            "\u662f\u5426\u9ad8\u4ef7\u503c": True,
                        }
                    ),
                    "hash",
                    "2026-07-15 20:00:00",
                    "2026-07-15 22:00:00",
                    "2026-07-15 22:00:00",
                ),
            )
            row = connection.execute(
                """
                SELECT comment_id, platform, platform_video_id, video_record_id,
                       comment_text, like_count, is_high_value, fields_json
                FROM video_comments_readable
                """
            ).fetchone()
            self.assertEqual(row["comment_id"], "comment-1")
            self.assertEqual(row["platform"], "B\u7ad9")
            self.assertEqual(row["video_record_id"], "rec_video")
            self.assertEqual(row["comment_text"], "\u8fd9\u662f\u4e00\u6761\u53ef\u8bfb\u8bc4\u8bba")
            self.assertEqual(row["like_count"], 12)
            self.assertEqual(row["is_high_value"], 1)
            self.assertEqual(json.loads(row["fields_json"])["\u5e73\u53f0\u89c6\u9891ID"], "BV1TEST")
            connection.close()

    def test_ensure_schema_recreates_all_readable_views(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sync.connect_db(Path(temp_dir) / "mirror.sqlite3")
            sync.ensure_schema(connection)
            view_names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'view'"
                ).fetchall()
            }
            self.assertEqual(view_names, set(sync.READABLE_VIEW_SQL))
            sync.ensure_schema(connection)
            recreated_view_names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'view'"
                ).fetchall()
            }
            self.assertEqual(recreated_view_names, set(sync.READABLE_VIEW_SQL))
            connection.close()

    def test_incremental_filter_uses_overlap_and_supported_operator(self):
        result = sync.incremental_filter("2026-07-15 22:00:30", 2)
        self.assertEqual(
            result,
            {
                "logic": "and",
                "conditions": [["最后修改时间", ">", "ExactDate(2026-07-15 21:58)"]],
            },
        )

    def test_apply_records_is_idempotent_and_advances_cursor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sync.connect_db(Path(temp_dir) / "mirror.sqlite3")
            sync.ensure_schema(connection)
            spec = sync.TableSpec("creators", "creators")
            first = sync.apply_table_records(
                connection,
                spec,
                "tbl_creator",
                [
                    {
                        "record_id": "rec1",
                        "fields": {"博主名称": "A", "最后修改时间": "2026-07-15 20:00:00"},
                        "modified_at": "2026-07-15 20:00:00",
                    }
                ],
                synced_at="2026-07-15 22:00:00",
                cursor_before=None,
            )
            connection.commit()
            self.assertEqual(first["inserted"], 1)
            second = sync.apply_table_records(
                connection,
                spec,
                "tbl_creator",
                [
                    {
                        "record_id": "rec1",
                        "fields": {"博主名称": "A", "最后修改时间": "2026-07-15 20:00:00"},
                        "modified_at": "2026-07-15 20:00:00",
                    },
                    {
                        "record_id": "rec2",
                        "fields": {"博主名称": "B", "最后修改时间": "2026-07-15 21:00:00"},
                        "modified_at": "2026-07-15 21:00:00",
                    },
                ],
                synced_at="2026-07-15 22:05:00",
                cursor_before="2026-07-15 20:00:00",
            )
            connection.commit()
            self.assertEqual(second["inserted"], 1)
            self.assertEqual(second["unchanged_overlap"], 1)
            self.assertEqual(second["cursor_after"], "2026-07-15 21:00:00")
            rows = connection.execute("SELECT record_id, fields_json FROM creators ORDER BY record_id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(json.loads(rows[1]["fields_json"])["博主名称"], "B")
            connection.close()

    def test_sync_fetches_all_tables_before_local_transaction(self):
        config = {
            "tables": {
                spec.config_key: {"table_id": f"tbl_{spec.config_key}"}
                for spec in sync.TABLES
            }
        }
        calls = []

        def failing_fetcher(config, table_id, *, cursor, overlap_minutes):
            calls.append(table_id)
            if table_id == "tbl_video_comments":
                raise RuntimeError("remote read failed")
            return (
                [
                    {
                        "record_id": f"rec_{table_id}",
                        "fields": {"最后修改时间": "2026-07-15 20:00:00"},
                        "modified_at": "2026-07-15 20:00:00",
                    }
                ],
                1,
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sync.connect_db(Path(temp_dir) / "mirror.sqlite3")
            sync.ensure_schema(connection)
            with self.assertRaisesRegex(RuntimeError, "remote read failed"):
                sync.sync_tables(
                    config,
                    connection,
                    full=False,
                    overlap_minutes=2,
                    fetcher=failing_fetcher,
                )
            count = connection.execute("SELECT COUNT(*) FROM creators").fetchone()[0]
            self.assertEqual(count, 0)
            connection.close()


if __name__ == "__main__":
    unittest.main()
