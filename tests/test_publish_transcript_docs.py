import argparse
import unittest
from pathlib import Path
from unittest import mock

import publish_transcript_docs_to_feishu as publisher
from sync_feishu_transcript_docs_to_local import FetchedDocument


class PublishTranscriptDocsTests(unittest.TestCase):
    def args(self, **overrides):
        values = {
            "existing_only": False,
            "overwrite": False,
            "update_existing": False,
            "max_readable_paragraphs": None,
            "max_raw_paragraphs": None,
            "dry_run": False,
            "parent_token": None,
            "parent_position": None,
            "retry_attempts": 2,
            "retry_delay_seconds": 0,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def row(self, document_url=""):
        return {
            "_record_id": "rec_video",
            "视频标题": "测试视频",
            "平台": ["B站"],
            "平台视频ID": "BV1TEST",
            "视频口播稿": document_url,
        }

    def process_patches(self):
        return (
            mock.patch.object(
                publisher,
                "pick_transcript_path",
                return_value=("清洗文案路径", Path("speech-clean.txt")),
            ),
            mock.patch.object(publisher, "read_text", return_value="第一段。\n\n第二段。"),
            mock.patch.object(
                publisher,
                "build_doc_xml",
                return_value="<title>B站 - 测试视频</title><h2>口播稿（可读版）</h2><p>正文</p>",
            ),
        )

    def test_parent_destination_uses_local_config(self):
        args = self.args()

        publisher.apply_parent_destination(
            args,
            {"transcript_docs": {"parent_token": "configured-parent"}},
        )

        self.assertEqual(args.parent_token, "configured-parent")
        self.assertIsNone(args.parent_position)

    def test_explicit_parent_destination_wins_over_config(self):
        args = self.args(parent_position="my_library")

        publisher.apply_parent_destination(
            args,
            {"transcript_docs": {"parent_token": "configured-parent"}},
        )

        self.assertIsNone(args.parent_token)
        self.assertEqual(args.parent_position, "my_library")

    def test_parent_destination_rejects_invalid_config(self):
        args = self.args()

        with self.assertRaisesRegex(RuntimeError, "transcript_docs must be an object"):
            publisher.apply_parent_destination(args, {"transcript_docs": "invalid"})

    def test_create_verifies_before_writing_base_url(self):
        events = []
        patches = self.process_patches()
        with (
            patches[0],
            patches[1],
            patches[2],
            mock.patch.object(
                publisher,
                "run_docs_create",
                side_effect=lambda *args, **kwargs: (
                    events.append("create")
                    or {
                        "data": {
                            "document": {
                                "url": "https://example.feishu.cn/docx/doc1",
                                "document_id": "doc1",
                            }
                        }
                    }
                ),
            ),
            mock.patch.object(
                publisher,
                "verify_published_transcript_doc",
                side_effect=lambda *args, **kwargs: (
                    events.append("verify")
                    or {"document_id": "doc1", "revision_id": 3}
                ),
            ),
            mock.patch.object(
                publisher,
                "update_video_doc_url",
                side_effect=lambda *args, **kwargs: events.append("base"),
            ),
        ):
            result = publisher.process_row(
                {"profile": "default"},
                self.row(),
                {},
                {},
                self.args(),
            )

        self.assertEqual(events, ["create", "verify", "base"])
        self.assertEqual(result["verified_revision_id"], 3)

    def test_failed_create_verification_does_not_write_base_url(self):
        patches = self.process_patches()
        with (
            patches[0],
            patches[1],
            patches[2],
            mock.patch.object(
                publisher,
                "run_docs_create",
                return_value={
                    "data": {
                        "document": {
                            "url": "https://example.feishu.cn/docx/doc1",
                            "document_id": "doc1",
                        }
                    }
                },
            ),
            mock.patch.object(
                publisher,
                "verify_published_transcript_doc",
                side_effect=RuntimeError("title-only document"),
            ),
            mock.patch.object(publisher, "update_video_doc_url") as update_base,
        ):
            with self.assertRaisesRegex(RuntimeError, "title-only document"):
                publisher.process_row(
                    {"profile": "default"},
                    self.row(),
                    {},
                    {},
                    self.args(),
                )

        update_base.assert_not_called()

    def test_read_back_verification_retries_incomplete_document(self):
        title = "B站 - 测试视频"
        complete = (
            f"<title>{title}</title>\n\n"
            "# 视频口播稿\n\n"
            "## 口播稿（可读版）\n\n正文。\n\n"
            "## 原始转写稿与来源说明\n"
        )
        with (
            mock.patch.object(
                publisher,
                "run_docs_fetch",
                side_effect=[
                    FetchedDocument("doc1", 2, f"<title>{title}</title>"),
                    FetchedDocument("doc1", 3, complete),
                ],
            ),
            mock.patch.object(publisher.time, "sleep") as sleep,
        ):
            result = publisher.verify_published_transcript_doc(
                {"profile": "default"},
                "https://example.feishu.cn/docx/doc1",
                title,
                expected_document_id="doc1",
                attempts=2,
                base_delay=0,
            )

        self.assertEqual(result, {"document_id": "doc1", "revision_id": 3})
        sleep.assert_called_once_with(0.0)


if __name__ == "__main__":
    unittest.main()
