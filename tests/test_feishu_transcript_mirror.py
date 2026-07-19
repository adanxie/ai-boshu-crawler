import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sync_feishu_base_to_local as base_sync
import sync_feishu_transcript_docs_to_local as doc_sync


class FeishuTranscriptMirrorTests(unittest.TestCase):
    def make_database(self, root: Path):
        connection = base_sync.connect_db(root / "mirror.sqlite3")
        base_sync.ensure_schema(connection)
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
                        "视频标题": "测试口播稿",
                        "平台": ["B站"],
                        "发布时间": "2026-07-19 10:00:00",
                        "视频口播稿": (
                            "[飞书口播稿](https://example.feishu.cn/docx/doc_token_1)"
                        ),
                    }
                ),
                "hash",
                "2026-07-19 12:00:00",
                "2026-07-19 12:01:00",
                "2026-07-19 12:01:00",
            ),
        )
        connection.commit()
        return connection

    def update_document_link(self, connection, value):
        row = connection.execute(
            "SELECT fields_json FROM videos WHERE record_id = 'rec_video'"
        ).fetchone()
        fields = json.loads(row["fields_json"])
        fields["视频口播稿"] = value
        connection.execute(
            "UPDATE videos SET fields_json = ?, modified_at = ? WHERE record_id = 'rec_video'",
            (base_sync.canonical_fields(fields), "2026-07-19 13:00:00"),
        )
        connection.commit()

    def test_extract_document_url_from_markdown_link(self):
        self.assertEqual(
            doc_sync.extract_document_url(
                "[飞书口播稿](https://example.feishu.cn/docx/doc_token_1)"
            ),
            "https://example.feishu.cn/docx/doc_token_1",
        )
        self.assertEqual(
            doc_sync.extract_document_url(
                "[https://old.feishu.cn/docx/old](https://example.feishu.cn/docx/new)"
            ),
            "https://example.feishu.cn/docx/new",
        )
        self.assertEqual(doc_sync.extract_document_url("https://example.com/docx/nope"), "")

    def test_mirror_then_skip_unchanged_revision(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]
            calls = []

            def first_fetch(profile, url, *, scope, revision_id=None):
                calls.append((scope, revision_id))
                return doc_sync.FetchedDocument("doc_token_1", 3, "# 标题\n\n正文")

            first = doc_sync.mirror_candidate(
                connection,
                candidate,
                profile="default",
                output_root=root / "docs",
                fetcher=first_fetch,
            )
            self.assertEqual(first.status, "mirrored")
            self.assertEqual(calls, [("full", None)])
            mirror_path = Path(first.local_markdown_path)
            self.assertTrue(mirror_path.is_file())
            self.assertEqual(mirror_path.read_text(encoding="utf-8"), "# 标题\n\n正文\n")

            calls.clear()

            def unchanged_fetch(profile, url, *, scope, revision_id=None):
                calls.append((scope, revision_id))
                return doc_sync.FetchedDocument("doc_token_1", 3, "")

            second = doc_sync.mirror_candidate(
                connection,
                candidate,
                profile="default",
                output_root=root / "docs",
                fetcher=unchanged_fetch,
            )
            self.assertEqual(second.status, "unchanged")
            self.assertEqual(calls, [("outline", None)])
            row = connection.execute(
                "SELECT * FROM video_transcript_mirrors_readable"
            ).fetchone()
            self.assertEqual(row["revision_id"], 3)
            self.assertEqual(row["sync_status"], "ok")
            connection.close()

    def test_fetch_failure_preserves_last_good_mirror(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]

            def good_fetch(profile, url, *, scope, revision_id=None):
                return doc_sync.FetchedDocument("doc_token_1", 2, "正文")

            doc_sync.sync_mirrors(
                connection,
                [candidate],
                profile="default",
                output_root=root / "docs",
                fetcher=good_fetch,
            )
            before = dict(
                connection.execute(
                    "SELECT * FROM video_transcript_mirrors WHERE video_record_id = 'rec_video'"
                ).fetchone()
            )

            def failing_fetch(profile, url, *, scope, revision_id=None):
                raise RuntimeError("permission denied")

            results = doc_sync.sync_mirrors(
                connection,
                [candidate],
                profile="default",
                output_root=root / "docs",
                fetcher=failing_fetch,
            )
            after = dict(
                connection.execute(
                    "SELECT * FROM video_transcript_mirrors WHERE video_record_id = 'rec_video'"
                ).fetchone()
            )
            self.assertEqual(results[0].status, "error")
            self.assertEqual(after["revision_id"], before["revision_id"])
            self.assertEqual(after["local_markdown_path"], before["local_markdown_path"])
            self.assertEqual(after["content_sha256"], before["content_sha256"])
            self.assertEqual(after["sync_status"], "error")
            self.assertIn("permission denied", after["error_message"])
            connection.close()

    def test_changed_url_failure_cannot_relabel_old_revision(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            first_candidate = doc_sync.load_candidates(connection)[0]

            def first_fetch(profile, url, *, scope, revision_id=None):
                return doc_sync.FetchedDocument("old_doc", 3, "旧正文")

            doc_sync.sync_mirrors(
                connection,
                [first_candidate],
                profile="default",
                output_root=root / "docs",
                fetcher=first_fetch,
            )
            old_row = dict(connection.execute("SELECT * FROM video_transcript_mirrors").fetchone())
            new_url = "https://example.feishu.cn/docx/doc_token_2"
            self.update_document_link(connection, f"[新文档]({new_url})")
            new_candidate = doc_sync.load_candidates(connection)[0]

            def failing_fetch(profile, url, *, scope, revision_id=None):
                raise RuntimeError("temporary failure")

            doc_sync.sync_mirrors(
                connection,
                [new_candidate],
                profile="default",
                output_root=root / "docs",
                fetcher=failing_fetch,
            )
            failed_row = dict(connection.execute("SELECT * FROM video_transcript_mirrors").fetchone())
            self.assertEqual(failed_row["document_url"], old_row["document_url"])
            self.assertEqual(failed_row["local_markdown_path"], old_row["local_markdown_path"])
            self.assertEqual(failed_row["sync_status"], "error")

            calls = []

            def retry_fetch(profile, url, *, scope, revision_id=None):
                calls.append((scope, revision_id))
                return doc_sync.FetchedDocument("new_doc", 3, "新正文")

            recovered = doc_sync.mirror_candidate(
                connection,
                new_candidate,
                profile="default",
                output_root=root / "docs",
                fetcher=retry_fetch,
            )
            self.assertEqual(calls, [("full", None)])
            self.assertEqual(recovered.status, "mirrored")
            recovered_row = connection.execute(
                "SELECT * FROM video_transcript_mirrors"
            ).fetchone()
            self.assertEqual(recovered_row["document_url"], new_url)
            self.assertEqual(recovered_row["document_id"], "new_doc")
            self.assertEqual(
                Path(recovered_row["local_markdown_path"]).read_text(encoding="utf-8"),
                "新正文\n",
            )
            connection.close()

    def test_metadata_failure_does_not_overwrite_last_good_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]

            def first_fetch(profile, url, *, scope, revision_id=None):
                return doc_sync.FetchedDocument("doc_token_1", 2, "上一版")

            first = doc_sync.mirror_candidate(
                connection,
                candidate,
                profile="default",
                output_root=root / "docs",
                fetcher=first_fetch,
            )
            old_path = Path(first.local_markdown_path)
            old_bytes = old_path.read_bytes()

            def changed_fetch(profile, url, *, scope, revision_id=None):
                if scope == "outline":
                    return doc_sync.FetchedDocument("doc_token_1", 3, "")
                return doc_sync.FetchedDocument("doc_token_1", 3, "下一版")

            with mock.patch.object(
                doc_sync, "write_json_atomic", side_effect=RuntimeError("metadata write failed")
            ):
                results = doc_sync.sync_mirrors(
                    connection,
                    [candidate],
                    profile="default",
                    output_root=root / "docs",
                    fetcher=changed_fetch,
                )
            row = connection.execute("SELECT * FROM video_transcript_mirrors").fetchone()
            self.assertEqual(results[0].status, "error")
            self.assertEqual(row["local_markdown_path"], str(old_path))
            self.assertEqual(row["revision_id"], 2)
            self.assertEqual(old_path.read_bytes(), old_bytes)
            connection.close()

    def test_invalid_document_link_is_recorded_as_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            self.update_document_link(connection, "不是文档链接")
            candidate = doc_sync.load_candidates(connection)[0]
            self.assertEqual(candidate.document_url, "")
            results = doc_sync.sync_mirrors(
                connection,
                [candidate],
                profile="default",
                output_root=root / "docs",
            )
            row = connection.execute("SELECT * FROM video_transcript_mirrors").fetchone()
            self.assertEqual(results[0].status, "error")
            self.assertEqual(row["sync_status"], "error")
            self.assertEqual(row["document_url"], "不是文档链接")
            connection.close()

    def test_process_lock_rejects_overlapping_runs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with doc_sync.mirror_run_lock(root):
                with self.assertRaisesRegex(RuntimeError, "already running"):
                    with doc_sync.mirror_run_lock(root):
                        self.fail("overlapping mirror run unexpectedly acquired the lock")

    def test_schema_exposes_mirror_state_without_changing_base_tables(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = self.make_database(Path(temp_dir))
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            self.assertIn("video_transcript_mirrors", tables)
            self.assertEqual(
                [spec.config_key for spec in base_sync.TABLES],
                ["creators", "videos", "favorites", "video_comments", "video_metric_snapshots"],
            )
            connection.close()


if __name__ == "__main__":
    unittest.main()
