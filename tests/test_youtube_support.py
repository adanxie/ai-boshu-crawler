from __future__ import annotations

import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import add_creator_to_feishu as add_creator
import cross_platform_model as cross_model
import download_all_platform_latest as orchestrator
import download_youtube_latest as youtube
import platform_metric_collectors as metric_collectors
import platform_schema as ps
import postprocess_bili_videos as transcript_postprocess


CHANNEL_ID = "UCA-mWX9CvCTVFWRMb9bKc9w"
VIDEO_ID = "xj5gZq159lM"


class YouTubePlatformSchemaTests(unittest.TestCase):
    def test_youtube_is_first_class_platform(self):
        self.assertIn(ps.PLATFORM_YOUTUBE, ps.PLATFORMS)
        self.assertEqual(
            ps.infer_youtube_channel_id(f"https://www.youtube.com/channel/{CHANNEL_ID}"),
            CHANNEL_ID,
        )
        self.assertEqual(
            ps.creator_platform_id(
                {"主页链接": f"https://www.youtube.com/channel/{CHANNEL_ID}"},
                ps.PLATFORM_YOUTUBE,
            ),
            CHANNEL_ID,
        )


class AddYouTubeCreatorTests(unittest.TestCase):
    def test_creator_controls_are_written_to_unified_fields(self):
        field_map = {
            "博主名称": {},
            "平台": {"type": "select", "multiple": True},
            "主页链接": {},
            "平台用户ID": {},
            "是否持续跟踪": {},
            "最近采集时间": {},
            cross_model.CREATOR_IDENTITY_FIELD: {},
            cross_model.CREATOR_COLLECTION_STRATEGY_FIELD: {},
        }
        values = add_creator.build_values(
            {
                "platform": "youtube",
                "name": "Dan Martell",
                "url": f"https://www.youtube.com/channel/{CHANNEL_ID}",
                "platform_id": CHANNEL_ID,
                "cross_platform_identity": "dan_martell",
                "collection_strategy": cross_model.CREATOR_STRATEGY_METRICS_ONLY,
            },
            field_map,
            track=True,
        )
        self.assertEqual(values[cross_model.CREATOR_IDENTITY_FIELD], "dan_martell")
        self.assertEqual(
            values[cross_model.CREATOR_COLLECTION_STRATEGY_FIELD],
            cross_model.CREATOR_STRATEGY_METRICS_ONLY,
        )

    def test_bilibili_metrics_only_is_rejected_before_schema_write(self):
        with self.assertRaisesRegex(RuntimeError, "does not support 仅采集数据"):
            add_creator.process_profile(
                {},
                "tbl",
                {},
                [],
                {
                    "platform": "bili",
                    "platform_id": "123",
                    "collection_strategy": cross_model.CREATOR_STRATEGY_METRICS_ONLY,
                },
                SimpleNamespace(dry_run=True),
            )

    def test_detect_and_fetch_profile_with_stable_channel_id(self):
        payload = {
            "id": CHANNEL_ID,
            "channel_id": CHANNEL_ID,
            "channel": "Dan Martell",
            "uploader": "Dan Martell",
            "channel_follower_count": 2_930_000,
        }
        with mock.patch.object(
            add_creator.bili,
            "run_command",
            return_value=SimpleNamespace(stdout=json.dumps(payload), stderr="", returncode=0),
        ) as run:
            profile = add_creator.fetch_youtube_profile("https://www.youtube.com/@danmartell")

        self.assertEqual(
            add_creator.detect_platform("https://www.youtube.com/@danmartell", "auto"),
            "youtube",
        )
        self.assertEqual(profile["platform_id"], CHANNEL_ID)
        self.assertEqual(profile["name"], "Dan Martell")
        self.assertEqual(profile["fans_number"], 2_930_000)
        self.assertEqual(
            profile["url"],
            f"https://www.youtube.com/channel/{CHANNEL_ID}",
        )
        command = run.call_args.args[0]
        self.assertIn("--js-runtimes", command)
        self.assertEqual(command[-1], "https://www.youtube.com/@danmartell/videos")

    def test_videos_tab_input_is_not_duplicated(self):
        payload = {
            "id": CHANNEL_ID,
            "channel_id": CHANNEL_ID,
            "channel": "Dan Martell",
        }
        with mock.patch.object(
            add_creator.bili,
            "run_command",
            return_value=SimpleNamespace(stdout=json.dumps(payload), stderr="", returncode=0),
        ) as run:
            add_creator.fetch_youtube_profile("https://www.youtube.com/@danmartell/videos")
        self.assertEqual(run.call_args.args[0][-1], "https://www.youtube.com/@danmartell/videos")

    def test_record_create_retries_select_option_propagation(self):
        with (
            mock.patch.object(
                add_creator,
                "run_lark_with_json",
                side_effect=[
                    RuntimeError("800030005 not_found"),
                    {"data": {"record_id_list": ["rec_youtube"]}},
                ],
            ) as run,
            mock.patch.object(add_creator.time, "sleep"),
        ):
            record_id, _ = add_creator.create_record(
                {},
                "tbl",
                {"博主名称": "Dan Martell", "平台": ["YouTube"]},
                dry_run=False,
            )
        self.assertEqual(record_id, "rec_youtube")
        self.assertEqual(run.call_count, 2)


class YouTubeDownloaderTests(unittest.TestCase):
    def test_dependency_precheck_requires_current_ytdlp_ejs_and_node(self):
        results = [
            SimpleNamespace(stdout="2026.07.04\n", stderr="", returncode=0),
            SimpleNamespace(stdout="v26.5.0\n", stderr="", returncode=0),
        ]
        with (
            mock.patch.object(youtube.base, "run_command", side_effect=results),
            mock.patch.object(youtube.importlib.metadata, "version", return_value="0.8.0"),
        ):
            dependencies = youtube.precheck_dependencies()
        self.assertEqual(dependencies["yt_dlp_ejs"], "0.8.0")
        self.assertEqual(dependencies["node"], "v26.5.0")

    def test_feishu_markdown_url_is_normalized_before_channel_listing(self):
        homepage = f"https://www.youtube.com/channel/{CHANNEL_ID}"
        self.assertEqual(
            youtube.channel_videos_url(f"[{homepage}]({homepage})", CHANNEL_ID),
            f"{homepage}/videos",
        )

    def test_prefers_original_caption_over_translations(self):
        languages = youtube.preferred_subtitle_languages(
            {
                "language": "en",
                "subtitles": {},
                "automatic_captions": {
                    "zh-Hans": [{}],
                    "en": [{}],
                    "en-orig": [{}],
                },
            }
        )
        self.assertEqual(languages, ["en-orig", "en"])

    def test_postprocess_prefers_original_caption_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            subtitles = Path(temp_dir) / "subtitles"
            subtitles.mkdir()
            translated = subtitles / f"{VIDEO_ID}.en.vtt"
            original = subtitles / f"{VIDEO_ID}.en-orig.vtt"
            translated.write_text("translated", encoding="utf-8")
            original.write_text("original", encoding="utf-8")
            candidates = transcript_postprocess.find_source_subtitles(Path(temp_dir))
        self.assertEqual(candidates[0].name, original.name)

    def test_download_command_uses_ejs_runtime_and_1080p_cap(self):
        info = {
            "id": VIDEO_ID,
            "channel_id": CHANNEL_ID,
            "webpage_url": f"https://www.youtube.com/watch?v={VIDEO_ID}",
            "language": "en",
            "automatic_captions": {"en-orig": [{}], "zh-Hans": [{}]},
            "subtitles": {},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "archive.txt"

            def fake_run(command, **kwargs):
                target = root / CHANNEL_ID / VIDEO_ID
                target.mkdir(parents=True, exist_ok=True)
                target.joinpath(f"{VIDEO_ID}.mp4").write_bytes(b"video")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with (
                mock.patch.object(youtube, "DOWNLOAD_ROOT", root),
                mock.patch.object(youtube, "ARCHIVE_PATH", archive),
                mock.patch.object(youtube.base, "run_command", side_effect=fake_run) as run,
            ):
                media_path, _, _ = youtube.download_video(info, retries=0)

        self.assertEqual(media_path.name, f"{VIDEO_ID}.mp4")
        command = run.call_args.args[0]
        self.assertIn("node", command)
        self.assertIn("bv*[height<=1080]+ba/b[height<=1080]", command)
        self.assertIn("en-orig", command)
        self.assertIn("subtitle:", " ".join(command))

    def test_metrics_only_strategy_is_explicit(self):
        row = {
            "博主名称": "Dan Martell",
            "平台": ps.PLATFORM_YOUTUBE,
            "平台用户ID": CHANNEL_ID,
            "主页链接": f"https://www.youtube.com/channel/{CHANNEL_ID}",
            "是否持续跟踪": True,
            "视频采集策略": "仅采集数据",
            "_record_id": "rec_creator",
        }
        with (
            mock.patch.object(youtube.base, "field_names", return_value={key: {} for key in row}),
            mock.patch.object(youtube.base, "list_records", return_value=[row]),
        ):
            creators = youtube.load_creators({"tables": {"creators": {"table_id": "tbl"}}})
        self.assertEqual(creators[0]["collection_strategy"], "仅采集数据")


class YouTubeMetricCollectorTests(unittest.TestCase):
    def test_collects_point_in_time_youtube_metrics(self):
        payload = {
            "id": VIDEO_ID,
            "view_count": 74191,
            "like_count": 3743,
            "comment_count": 253,
            "channel_follower_count": 2_930_000,
        }
        completed = SimpleNamespace(
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        )
        with mock.patch.object(metric_collectors.subprocess, "run", return_value=completed):
            result = metric_collectors.collect_youtube(
                {
                    "平台视频ID": VIDEO_ID,
                    "视频链接": f"https://www.youtube.com/watch?v={VIDEO_ID}",
                }
            )
        self.assertEqual(result["source"], "youtube-ytdlp")
        self.assertEqual(result["metrics"]["播放量"], 74191)
        self.assertEqual(result["metrics"]["粉丝数快照"], 2_930_000)


class YouTubeOrchestratorTests(unittest.TestCase):
    def test_youtube_command_is_isolated_and_bounded(self):
        args = Namespace(
            youtube_videos_per_creator=3,
            youtube_recent_days=7,
            youtube_retries=1,
            youtube_max_creators=2,
            youtube_max_total_videos=4,
            dry_run=True,
        )
        command = orchestrator.build_youtube_download_command(args)
        self.assertTrue(command[1].endswith("download_youtube_latest.py"))
        self.assertIn("--max-total-videos", command)
        self.assertIn("--dry-run", command)

    def test_metrics_only_summary_does_not_trigger_postprocess(self):
        args = Namespace(postprocess=True, dry_run=False)
        self.assertFalse(
            orchestrator.should_postprocess(
                args,
                Path("youtube-manifest.json"),
                {"downloaded": 0, "created_video_records": 1},
            )
        )


if __name__ == "__main__":
    unittest.main()
