import hashlib
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import generate_creator_insight_dashboard as dashboard
import sync_feishu_base_to_local as base_sync


class CreatorInsightDashboardTests(unittest.TestCase):
    def test_only_current_hash_verified_transcript_mirror_is_exposed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = base_sync.connect_db(root / "mirror.sqlite3")
            base_sync.ensure_schema(connection)
            document_url = "https://example.feishu.cn/docx/doc_token_1"
            connection.execute(
                """
                INSERT INTO videos (
                    record_id, fields_json, payload_hash, modified_at, first_seen_at, last_synced_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "rec_video",
                    base_sync.canonical_fields(
                        {
                            "视频标题": "镜像验证",
                            "平台": ["B站"],
                            "发布时间": "2026-07-19 10:00:00",
                            "视频口播稿": f"[飞书原文]({document_url})",
                        }
                    ),
                    "hash",
                    "2026-07-19 12:00:00",
                    "2026-07-19 12:01:00",
                    "2026-07-19 12:01:00",
                ),
            )
            mirror_path = root / "transcript.md"
            mirror_bytes = "飞书正文\n".encode("utf-8")
            mirror_path.write_bytes(mirror_bytes)
            digest = hashlib.sha256(mirror_bytes).hexdigest()
            connection.execute(
                """
                INSERT INTO video_transcript_mirrors (
                    video_record_id, document_url, document_id, revision_id,
                    local_markdown_path, content_scope, extractor_version,
                    content_sha256, content_bytes, sync_status,
                    checked_at, mirrored_at, source_video_modified_at
                ) VALUES (?, ?, ?, ?, ?, 'readable_transcript', 1, ?, ?, 'ok', ?, ?, ?)
                """,
                (
                    "rec_video",
                    document_url,
                    "doc_token_1",
                    1,
                    str(mirror_path),
                    digest,
                    len(mirror_bytes),
                    "2026-07-19 12:02:00",
                    "2026-07-19 12:02:00",
                    "2026-07-19 12:00:00",
                ),
            )
            connection.commit()
            start = datetime(2026, 7, 19, 0, 0, 0)
            end = datetime(2026, 7, 19, 23, 59, 59)

            current = dashboard.load_videos(connection, start, end)[0]
            self.assertTrue(current["transcript_mirror_url"].startswith("file:"))
            self.assertNotIn("cleaned_transcript_path", current)

            connection.execute(
                "UPDATE video_transcript_mirrors SET content_scope = 'full_document'"
            )
            connection.commit()
            wrong_scope = dashboard.load_videos(connection, start, end)[0]
            self.assertEqual(wrong_scope["transcript_mirror_url"], "")
            connection.execute(
                "UPDATE video_transcript_mirrors SET content_scope = 'readable_transcript'"
            )
            connection.commit()

            connection.execute(
                "UPDATE video_transcript_mirrors SET document_url = ?",
                ("https://example.feishu.cn/docx/other",),
            )
            connection.commit()
            stale = dashboard.load_videos(connection, start, end)[0]
            self.assertEqual(stale["transcript_mirror_url"], "")

            connection.execute(
                "UPDATE video_transcript_mirrors SET document_url = ?",
                (document_url,),
            )
            connection.commit()
            mirror_path.write_text("被修改", encoding="utf-8")
            corrupt = dashboard.load_videos(connection, start, end)[0]
            self.assertEqual(corrupt["transcript_mirror_url"], "")
            connection.close()


if __name__ == "__main__":
    unittest.main()
