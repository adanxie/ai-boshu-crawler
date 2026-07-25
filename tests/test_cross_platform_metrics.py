from __future__ import annotations

import tempfile
import unittest
from argparse import Namespace
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import cross_platform_model as model
import platform_schema as ps
import postprocess_platform_videos as postprocess
import refresh_video_metric_snapshots as refresh
import sync_content_works as content_sync
import sync_douyin_to_feishu as douyin_sync
import sync_xiaohongshu_to_feishu as xhs_sync


def publication(
    record_id: str,
    platform: str,
    title: str,
    published_at: datetime,
    *,
    creator_id: str = "creator_1",
    duration: int | None = 60,
) -> dict:
    return {
        "_record_id": record_id,
        "视频标题": title,
        "平台": platform,
        "平台视频ID": f"id_{record_id}",
        "发布时间": model.format_datetime(published_at),
        "时长秒": duration,
        "关联博主": [{"id": creator_id}],
        model.CONTENT_WORK_LINK_FIELD: [],
        "_creator_names": ["测试博主"],
    }


class CompactNumberTests(unittest.TestCase):
    def test_compact_counts(self):
        self.assertEqual(model.compact_number_to_int("1.3万"), 13000)
        self.assertEqual(model.compact_number_to_int("2.4w"), 24000)
        self.assertEqual(model.compact_number_to_int("1.2K"), 1200)
        self.assertEqual(model.compact_number_to_int("4,108"), 4108)
        self.assertIsNone(model.compact_number_to_int("--"))

    def test_invalid_count_is_not_silently_coerced(self):
        with self.assertRaises(ValueError):
            model.compact_number_to_int("点赞很多")


class ContentMatchTests(unittest.TestCase):
    def test_same_content_on_different_platforms_auto_matches(self):
        published = datetime(2026, 7, 1, 10, 0)
        left = publication("bili", ps.PLATFORM_BILI, "开源不会让你少赚钱，而是让你多赚钱", published)
        right = publication(
            "douyin",
            ps.PLATFORM_DOUYIN,
            "开源不会让你少赚钱，而是让你多赚钱 #商业 #开源",
            published + timedelta(hours=5),
            duration=62,
        )
        evidence = model.publication_match(left, right)
        self.assertTrue(evidence.eligible)
        self.assertTrue(evidence.auto_match)
        self.assertGreater(evidence.title_score, 0.95)

    def test_same_platform_never_auto_matches(self):
        published = datetime(2026, 7, 1, 10, 0)
        left = publication("one", ps.PLATFORM_BILI, "相同标题", published)
        right = publication("two", ps.PLATFORM_BILI, "相同标题", published)
        evidence = model.publication_match(left, right)
        self.assertFalse(evidence.eligible)
        self.assertFalse(evidence.auto_match)

    def test_weak_candidate_stays_manual(self):
        published = datetime(2026, 7, 1, 10, 0)
        left = publication("bili", ps.PLATFORM_BILI, "Claude Code 自动化教程", published)
        right = publication("xhs", ps.PLATFORM_XIAOHONGSHU, "今天吃什么", published + timedelta(hours=2))
        evidence = model.publication_match(left, right)
        self.assertFalse(evidence.auto_match)

    def test_cross_platform_identity_connects_separate_creator_rows(self):
        published = datetime(2026, 7, 1, 10, 0)
        left = publication(
            "bili",
            ps.PLATFORM_BILI,
            "同一条内容的完整标题",
            published,
            creator_id="bili_creator",
        )
        right = publication(
            "douyin",
            ps.PLATFORM_DOUYIN,
            "同一条内容的完整标题 #测试",
            published + timedelta(hours=4),
            creator_id="douyin_creator",
        )
        left["_creator_identity_keys"] = ["creator_group_1"]
        right["_creator_identity_keys"] = ["creator_group_1"]
        evidence = model.publication_match(left, right)
        self.assertEqual(evidence.creator_score, 1.0)
        self.assertTrue(evidence.creator_identity_match)
        self.assertTrue(evidence.auto_match)

    def test_exact_title_without_creator_identity_does_not_auto_match(self):
        published = datetime(2026, 7, 1, 10, 0)
        left = publication(
            "bili",
            ps.PLATFORM_BILI,
            "完全相同但可能被转载的长标题",
            published,
            creator_id="bili_creator",
        )
        right = publication(
            "douyin",
            ps.PLATFORM_DOUYIN,
            "完全相同但可能被转载的长标题",
            published + timedelta(hours=1),
            creator_id="douyin_creator",
        )
        evidence = model.publication_match(left, right)
        self.assertFalse(evidence.creator_identity_match)
        self.assertFalse(evidence.auto_match)

    def test_content_text_can_confirm_edited_cross_platform_titles(self):
        published = datetime(2026, 7, 1, 10, 0)
        left = publication(
            "bili",
            ps.PLATFORM_BILI,
            "AI自动化工作流完整教程",
            published,
            creator_id="bili_creator",
        )
        right = publication(
            "xhs",
            ps.PLATFORM_XIAOHONGSHU,
            "AI工作流实战记录",
            published + timedelta(hours=8),
            creator_id="xhs_creator",
            duration=None,
        )
        shared_script = "这是同一个视频的核心口播文案，用来验证跨平台内容相似度。" * 8
        left["_content_text"] = shared_script
        right["_content_text"] = shared_script + " 小红书版本结尾略有调整。"
        left["_creator_identity_keys"] = ["creator_group_1"]
        right["_creator_identity_keys"] = ["creator_group_1"]

        evidence = model.publication_match(left, right)

        self.assertIsNotNone(evidence.content_score)
        self.assertGreater(evidence.content_score, 0.9)
        self.assertTrue(evidence.auto_match)

    def test_content_text_never_bypasses_creator_identity(self):
        published = datetime(2026, 7, 1, 10, 0)
        left = publication(
            "bili",
            ps.PLATFORM_BILI,
            "AI自动化工作流完整教程",
            published,
            creator_id="bili_creator",
        )
        right = publication(
            "douyin",
            ps.PLATFORM_DOUYIN,
            "AI工作流实战记录",
            published + timedelta(hours=8),
            creator_id="douyin_creator",
        )
        left["_content_text"] = "相同口播文案" * 30
        right["_content_text"] = left["_content_text"]

        evidence = model.publication_match(left, right)

        self.assertGreater(evidence.content_score or 0, 0.9)
        self.assertFalse(evidence.creator_identity_match)
        self.assertFalse(evidence.auto_match)

    def test_content_text_is_loaded_only_from_project_local_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            clean_path = root / "downloads" / "video" / "speech-clean.txt"
            clean_path.parent.mkdir(parents=True)
            clean_path.write_text("项目内的口播文案", encoding="utf-8")
            videos = [{"清洗文案路径": str(clean_path)}]

            with mock.patch.object(content_sync, "ROOT", root):
                content_sync.add_content_text(videos)

            self.assertEqual(videos[0]["_content_text"], "项目内的口播文案")
            self.assertEqual(videos[0]["_content_text_source"], "清洗文案路径")


class SingletonReconciliationTests(unittest.TestCase):
    def test_generated_singleton_can_be_revisited(self):
        video = publication(
            "video_1",
            ps.PLATFORM_DOUYIN,
            "测试视频",
            datetime(2026, 7, 1, 10, 0),
        )
        video[model.CONTENT_WORK_LINK_FIELD] = [{"id": "work_1"}]
        work = {
            "_record_id": "work_1",
            "作品标识": "work_abc",
            "匹配状态": "仅单平台",
            model.CONTENT_WORK_REVERSE_LINK_FIELD: [{"id": "video_1"}],
        }
        self.assertEqual(content_sync.generated_singleton_work(video, {"work_1": work}), work)

    def test_manually_confirmed_work_is_not_revisited(self):
        video = publication(
            "video_1",
            ps.PLATFORM_DOUYIN,
            "测试视频",
            datetime(2026, 7, 1, 10, 0),
        )
        video[model.CONTENT_WORK_LINK_FIELD] = [{"id": "work_1"}]
        work = {
            "_record_id": "work_1",
            "作品标识": "work_abc",
            "匹配状态": "人工确认",
            model.CONTENT_WORK_REVERSE_LINK_FIELD: [{"id": "video_1"}],
        }
        self.assertIsNone(content_sync.generated_singleton_work(video, {"work_1": work}))

    def test_snapshot_links_follow_current_publication_work(self):
        video = publication(
            "video_1",
            ps.PLATFORM_BILI,
            "测试视频",
            datetime(2026, 7, 1, 10, 0),
        )
        video[model.CONTENT_WORK_LINK_FIELD] = [{"id": "target_work"}]
        repairs = content_sync.snapshot_link_repairs(
            [
                {
                    "_record_id": "snapshot_1",
                    "关联视频": [{"id": "video_1"}],
                    model.CONTENT_WORK_LINK_FIELD: [{"id": "old_work"}],
                }
            ],
            {"video_1": video},
        )
        self.assertEqual(repairs, {("target_work",): ["snapshot_1"]})


class CheckpointSelectionTests(unittest.TestCase):
    def test_t3_is_due_relative_to_platform_publish_time(self):
        published = datetime(2026, 7, 1, 10, 0)
        video = publication("video_1", ps.PLATFORM_DOUYIN, "测试视频", published)
        now = datetime(2026, 7, 4, 11, 0)
        candidates, ignored = refresh.build_scheduled_candidates(
            [video],
            set(),
            checkpoints=[model.CHECKPOINT_T3, model.CHECKPOINT_T7],
            now=now,
            enabled_from=datetime(2026, 7, 4, 0, 0),
            max_lag_hours=6,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["checkpoint"], model.CHECKPOINT_T3)
        self.assertEqual(candidates[0]["target_at"], datetime(2026, 7, 4, 10, 0))
        self.assertEqual(ignored["future"], 1)

    def test_existing_snapshot_key_is_idempotent(self):
        published = datetime(2026, 7, 1, 10, 0)
        video = publication("video_1", ps.PLATFORM_BILI, "测试视频", published)
        key = model.snapshot_unique_key("video_1", model.CHECKPOINT_T3)
        candidates, ignored = refresh.build_scheduled_candidates(
            [video],
            {key},
            checkpoints=[model.CHECKPOINT_T3],
            now=datetime(2026, 7, 4, 11, 0),
            enabled_from=datetime(2026, 7, 4, 0, 0),
            max_lag_hours=6,
        )
        self.assertEqual(candidates, [])
        self.assertEqual(ignored["existing"], 1)

    def test_overdue_data_is_not_falsely_labeled_t3(self):
        published = datetime(2026, 7, 1, 10, 0)
        video = publication("video_1", ps.PLATFORM_BILI, "测试视频", published)
        candidates, ignored = refresh.build_scheduled_candidates(
            [video],
            set(),
            checkpoints=[model.CHECKPOINT_T3],
            now=datetime(2026, 7, 5, 10, 0),
            enabled_from=datetime(2026, 7, 4, 0, 0),
            max_lag_hours=6,
        )
        self.assertEqual(candidates, [])
        self.assertEqual(ignored["overdue"], 1)

    def test_daily_window_includes_targets_due_during_previous_day(self):
        published = datetime(2026, 7, 21, 21, 0)
        video = publication("video_1", ps.PLATFORM_DOUYIN, "测试视频", published)
        candidates, ignored = refresh.build_scheduled_candidates(
            [video],
            set(),
            checkpoints=[model.CHECKPOINT_T3],
            now=datetime(2026, 7, 25, 20, 0),
            enabled_from=datetime(2026, 7, 12, 0, 0),
            max_lag_hours=model.DEFAULT_CHECKPOINT_MAX_LAG_HOURS,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["target_at"], datetime(2026, 7, 24, 21, 0))
        self.assertEqual(ignored["overdue"], 0)

    def test_daily_window_rejects_targets_older_than_scheduler_grace(self):
        published = datetime(2026, 7, 21, 17, 0)
        video = publication("video_1", ps.PLATFORM_DOUYIN, "测试视频", published)
        candidates, ignored = refresh.build_scheduled_candidates(
            [video],
            set(),
            checkpoints=[model.CHECKPOINT_T3],
            now=datetime(2026, 7, 25, 20, 0),
            enabled_from=datetime(2026, 7, 12, 0, 0),
            max_lag_hours=model.DEFAULT_CHECKPOINT_MAX_LAG_HOURS,
        )
        self.assertEqual(candidates, [])
        self.assertEqual(ignored["overdue"], 1)


class MetadataOnlySyncTests(unittest.TestCase):
    def test_postprocess_skips_metrics_only_row_without_media(self):
        result = postprocess.process_video(
            {},
            {
                "_record_id": "video_record",
                "平台": ps.PLATFORM_DOUYIN,
                "平台视频ID": "123",
                model.DOWNLOAD_STRATEGY_FIELD: model.DOWNLOAD_STRATEGY_METRICS_ONLY,
            },
            Namespace(),
        )
        self.assertEqual(result["status"], "skipped_metrics_only")

    def test_douyin_metadata_only_row_skips_download(self):
        field_map = {
            name: {"name": name}
            for name in [
                "视频标题",
                "平台",
                "平台视频ID",
                "视频链接",
                "关联博主",
                "视频下载状态",
                "音频状态",
                "转写状态",
                model.DOWNLOAD_STRATEGY_FIELD,
            ]
        }
        item = {
            "title": "测试",
            "aweme_id": "123",
            "video_url": "https://www.douyin.com/video/123",
            "metadata_only": True,
        }
        result = douyin_sync.create_video(
            {}, item, {"_record_id": "creator"}, field_map, "确认独立", "test", dry_run=True
        )
        values = dict(zip(result["fields"], result["row"]))
        self.assertEqual(values["视频下载状态"], "跳过")
        self.assertEqual(values[model.DOWNLOAD_STRATEGY_FIELD], model.DOWNLOAD_STRATEGY_METRICS_ONLY)

    def test_xhs_metadata_only_row_skips_download(self):
        field_map = {
            name: {"name": name}
            for name in [
                "视频标题",
                "平台",
                "平台视频ID",
                "视频链接",
                "关联博主",
                "视频下载状态",
                model.DOWNLOAD_STRATEGY_FIELD,
            ]
        }
        item = {
            "title": "测试",
            "note_id": "6a0000000000000012345678",
            "note_url": "https://www.xiaohongshu.com/explore/6a0000000000000012345678",
            "metadata_only": True,
        }
        result = xhs_sync.create_video(
            {}, item, {"_record_id": "creator"}, field_map, "确认独立", "test", dry_run=True
        )
        values = dict(zip(result["fields"], result["row"]))
        self.assertEqual(values["视频下载状态"], "跳过")
        self.assertEqual(values[model.DOWNLOAD_STRATEGY_FIELD], model.DOWNLOAD_STRATEGY_METRICS_ONLY)


if __name__ == "__main__":
    unittest.main()
