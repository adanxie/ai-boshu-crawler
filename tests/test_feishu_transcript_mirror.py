import json
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

import sync_feishu_base_to_local as base_sync
import sync_feishu_transcript_docs_to_local as doc_sync


class FeishuTranscriptMirrorTests(unittest.TestCase):
    @staticmethod
    def full_document(body="### 第一节\n\n可读正文", *, callout=True):
        note = (
            '<callout emoji="📝">\n由智能体整理的阅读说明。\n</callout>\n\n'
            if callout
            else ""
        )
        return (
            "<title>B站 - 测试博主 - 测试口播稿</title>\n\n"
            "# 视频口播稿\n\n"
            "## 基本信息\n\n重复的表格字段\n\n"
            "## 内容摘要\n\n重复的摘要\n\n"
            "## 关键要点\n\n重复的要点\n\n"
            "## 口播稿（可读版）\n\n"
            f"{note}{body}\n\n"
            "## 原始转写稿与来源说明\n\n"
            "### 原始转写稿\n\n原始 ASR"
        )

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

    def test_docs_fetch_retries_explicit_retryable_rate_limit(self):
        rate_limit = CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=json.dumps(
                {
                    "ok": False,
                    "error": {
                        "type": "api",
                        "subtype": "rate_limit",
                        "code": 99991400,
                        "message": "request trigger frequency limit",
                        "retryable": True,
                    },
                }
            ),
        )
        success = CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                {
                    "ok": True,
                    "data": {
                        "document": {
                            "document_id": "doc_token_1",
                            "revision_id": 3,
                            "content": self.full_document(),
                        }
                    },
                }
            ),
            stderr="",
        )
        with (
            mock.patch.object(doc_sync, "resolve_lark_cli_binary", return_value=Path("lark-cli")),
            mock.patch.object(
                doc_sync.lark_cli_runtime,
                "run_lark_cli_command",
                side_effect=[rate_limit, success],
            ),
            mock.patch.object(doc_sync.time, "sleep") as sleep,
            mock.patch.object(doc_sync.time, "monotonic", side_effect=[0.0, 0.0, 2.0, 2.0]),
        ):
            doc_sync._last_fetch_started_at = None
            result = doc_sync.run_docs_fetch(
                "default", "https://example.feishu.cn/docx/doc_token_1", scope="full"
            )
        self.assertEqual(result.document_id, "doc_token_1")
        self.assertIn(mock.call(2), sleep.call_args_list)

    def test_docs_fetch_retries_network_timeout_without_retryable_flag(self):
        timeout = CompletedProcess(
            args=[],
            returncode=4,
            stdout="",
            stderr=json.dumps(
                {
                    "ok": False,
                    "error": {
                        "type": "network",
                        "subtype": "timeout",
                        "message": "API call failed: server time out error",
                    },
                }
            ),
        )
        success = CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                {
                    "ok": True,
                    "data": {
                        "document": {
                            "document_id": "doc_token_1",
                            "revision_id": 3,
                            "content": self.full_document(),
                        }
                    },
                }
            ),
            stderr="",
        )
        with (
            mock.patch.object(doc_sync, "resolve_lark_cli_binary", return_value=Path("lark-cli")),
            mock.patch.object(
                doc_sync.lark_cli_runtime,
                "run_lark_cli_command",
                side_effect=[timeout, success],
            ) as run_fetch,
            mock.patch.object(doc_sync.time, "sleep") as sleep,
            mock.patch.object(doc_sync.time, "monotonic", side_effect=[0.0, 0.0, 2.0, 2.0]),
        ):
            doc_sync._last_fetch_started_at = None
            result = doc_sync.run_docs_fetch(
                "default", "https://example.feishu.cn/docx/doc_token_1", scope="full"
            )
        self.assertEqual(result.document_id, "doc_token_1")
        self.assertEqual(run_fetch.call_count, 2)
        self.assertIn(mock.call(2), sleep.call_args_list)

    def test_extract_only_readable_transcript_section(self):
        extracted = doc_sync.extract_readable_transcript_markdown(
            self.full_document("### 第一节\n\n第一段。\n\n### 第二节\n\n第二段。")
        )
        self.assertEqual(
            extracted,
            "<title>B站 - 测试博主 - 测试口播稿</title>\n\n"
            "# 视频口播稿\n\n"
            "### 第一节\n\n第一段。\n\n### 第二节\n\n第二段。\n",
        )
        self.assertNotIn("内容摘要", extracted)
        self.assertNotIn("原始 ASR", extracted)
        self.assertNotIn("callout", extracted)

    def test_readable_transcript_section_must_be_unique(self):
        with self.assertRaisesRegex(RuntimeError, "found 0"):
            doc_sync.extract_readable_transcript_markdown("# 视频口播稿\n\n没有指定章节")
        duplicate = self.full_document() + "\n\n## 口播稿（可读版）\n\n重复"
        with self.assertRaisesRegex(RuntimeError, "found 2"):
            doc_sync.extract_readable_transcript_markdown(duplicate)

    def test_mirror_then_skip_unchanged_revision(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]
            calls = []

            def first_fetch(profile, url, *, scope, revision_id=None):
                calls.append((scope, revision_id))
                return doc_sync.FetchedDocument(
                    "doc_token_1", 3, self.full_document("### 标题\n\n正文")
                )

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
            self.assertEqual(
                mirror_path.read_text(encoding="utf-8"),
                "<title>B站 - 测试博主 - 测试口播稿</title>\n\n"
                "# 视频口播稿\n\n### 标题\n\n正文\n",
            )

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
            self.assertEqual(row["content_scope"], doc_sync.CONTENT_SCOPE)
            self.assertEqual(row["extractor_version"], doc_sync.EXTRACTOR_VERSION)
            self.assertEqual(row["sync_status"], "ok")
            connection.close()

    def test_same_revision_with_modified_local_file_is_refetched(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]

            def first_fetch(profile, url, *, scope, revision_id=None):
                return doc_sync.FetchedDocument(
                    "doc_token_1", 3, self.full_document("### 标题\n\n权威正文")
                )

            first = doc_sync.mirror_candidate(
                connection,
                candidate,
                profile="default",
                output_root=root / "docs",
                fetcher=first_fetch,
            )
            mirror_path = Path(first.local_markdown_path)
            mirror_path.write_text("手工篡改", encoding="utf-8")
            calls = []

            def repair_fetch(profile, url, *, scope, revision_id=None):
                calls.append((scope, revision_id))
                if scope == "outline":
                    return doc_sync.FetchedDocument("doc_token_1", 3, "")
                return doc_sync.FetchedDocument(
                    "doc_token_1", 3, self.full_document("### 标题\n\n权威正文")
                )

            repaired = doc_sync.mirror_candidate(
                connection,
                candidate,
                profile="default",
                output_root=root / "docs",
                fetcher=repair_fetch,
            )
            self.assertEqual(repaired.status, "mirrored")
            self.assertEqual(calls, [("outline", None), ("full", 3)])
            self.assertIn("权威正文", mirror_path.read_text(encoding="utf-8"))
            connection.close()

    def test_fetch_failure_preserves_last_good_mirror(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]

            def good_fetch(profile, url, *, scope, revision_id=None):
                return doc_sync.FetchedDocument(
                    "doc_token_1", 2, self.full_document("正文")
                )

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
                return doc_sync.FetchedDocument(
                    "old_doc", 3, self.full_document("旧正文")
                )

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
                return doc_sync.FetchedDocument(
                    "new_doc", 3, self.full_document("新正文")
                )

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
                "<title>B站 - 测试博主 - 测试口播稿</title>\n\n"
                "# 视频口播稿\n\n新正文\n",
            )
            connection.close()

    def test_metadata_failure_does_not_overwrite_last_good_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]

            def first_fetch(profile, url, *, scope, revision_id=None):
                return doc_sync.FetchedDocument(
                    "doc_token_1", 2, self.full_document("上一版")
                )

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
                return doc_sync.FetchedDocument(
                    "doc_token_1", 3, self.full_document("下一版")
                )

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

    def test_result_sink_keeps_completed_work_if_progress_reporting_raises(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            connection = self.make_database(root)
            candidate = doc_sync.load_candidates(connection)[0]
            results = []

            def fetch(profile, url, *, scope, revision_id=None):
                return doc_sync.FetchedDocument(
                    "doc_token_1", 3, self.full_document("已完成正文")
                )

            with mock.patch.object(
                doc_sync,
                "emit_durable",
                side_effect=OSError(22, "Invalid argument"),
            ):
                with self.assertRaises(OSError):
                    doc_sync.sync_mirrors(
                        connection,
                        [candidate],
                        profile="default",
                        output_root=root / "docs",
                        fetcher=fetch,
                        result_sink=results,
                    )

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].status, "mirrored")
            row = connection.execute(
                "SELECT * FROM video_transcript_mirrors"
            ).fetchone()
            self.assertEqual(row["sync_status"], "ok")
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
            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(video_transcript_mirrors)"
                )
            }
            self.assertTrue(
                {
                    "content_scope",
                    "extractor_version",
                    "source_content_sha256",
                    "source_content_bytes",
                }.issubset(columns)
            )
            self.assertEqual(
                [spec.config_key for spec in base_sync.TABLES],
                ["creators", "videos", "favorites", "video_comments", "video_metric_snapshots"],
            )
            connection.close()


if __name__ == "__main__":
    unittest.main()
