from __future__ import annotations

import json
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SKILL_SCRIPT_DIR = ROOT / ".agents" / "skills" / "xhs-video-home" / "scripts"
sys.path.insert(0, str(SKILL_SCRIPT_DIR))

import cdp_page  # noqa: E402
import download_all_platform_latest as all_latest  # noqa: E402
import download_home_videos as home  # noqa: E402
import download_xiaohongshu_latest as latest  # noqa: E402


def timing_args(output_root: Path) -> Namespace:
    return Namespace(
        output_root=str(output_root),
        cdp_url=None,
        profile_limit=3,
        profile_order=False,
        all_notes=False,
        no_verify_click=False,
        dry_run=False,
        random_seed=7,
        profile_dwell_min_ms=0,
        profile_dwell_max_ms=0,
        creator_cooldown_min_ms=0,
        creator_cooldown_max_ms=0,
        scroll_min_ms=0,
        scroll_max_ms=0,
        click_move_min_ms=0,
        click_move_max_ms=0,
        click_hover_min_ms=0,
        click_hover_max_ms=0,
        click_press_min_ms=0,
        click_press_max_ms=0,
        click_steps_min=2,
        click_steps_max=2,
        signed_url_timeout_ms=100,
        audio_format="m4a",
        timeout=10,
        xhs_timeout=2,
        downloader_dir=None,
        proxy=None,
    )


class FakeDiscoveryPage:
    def __init__(self):
        self.url = "about:blank"
        self.profile_navigations = 0
        self.mouse = SimpleNamespace()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None

    def set_default_timeout(self, timeout_ms):
        self.timeout_ms = timeout_ms

    def activate(self):
        return None

    def goto(self, url, *, wait_until):
        self.profile_navigations += 1
        self.url = url
        if "bbbbbbbbbbbbbbbb" in url:
            self.url = "https://www.xiaohongshu.com/website-login/captcha"

    def wait_for_selector(self, selector, *, state, timeout):
        if "website-login/captcha" in self.url:
            raise home.CdpTimeoutError("security page")

    def wait_for_timeout(self, timeout_ms):
        return None

    def body_text(self, *, timeout_ms=1500):
        return "安全验证" if "website-login/captcha" in self.url else ""

    def evaluate(self, script, arg=home._MISSING if hasattr(home, "_MISSING") else None):
        if "return out.sort" not in script:
            return None
        return [
            {
                "note_id": "6a5000010000000012345678",
                "note_url": "https://www.xiaohongshu.com/explore/6a5000010000000012345678?xsec_token=valid-token",
                "title": "测试视频",
                "raw_text": "测试视频正文",
                "cover_url": "https://example.com/cover.jpg",
                "video_marker": True,
                "is_pinned": False,
                "top": 0,
                "left": 0,
            }
        ]


class TokenAndDiscoveryTests(unittest.TestCase):
    def test_xsec_token_must_be_non_empty(self):
        self.assertTrue(home.has_xsec_token("https://www.xiaohongshu.com/explore/id?xsec_token=abc"))
        self.assertFalse(home.has_xsec_token("https://www.xiaohongshu.com/explore/id?xsec_token="))
        self.assertFalse(home.has_xsec_token("https://www.xiaohongshu.com/explore/id"))

    def test_security_stop_keeps_already_discovered_urls(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            discovery_path = temp / "discovery.json"
            creators = [
                {
                    "key": "creator_a",
                    "name": "A",
                    "url": "https://www.xiaohongshu.com/user/profile/aaaaaaaaaaaaaaaa",
                    "user_id": "aaaaaaaaaaaaaaaa",
                },
                {
                    "key": "creator_b",
                    "name": "B",
                    "url": "https://www.xiaohongshu.com/user/profile/bbbbbbbbbbbbbbbb",
                    "user_id": "bbbbbbbbbbbbbbbb",
                },
                {
                    "key": "creator_c",
                    "name": "C",
                    "url": "https://www.xiaohongshu.com/user/profile/cccccccccccccccc",
                    "user_id": "cccccccccccccccc",
                },
            ]
            fake_page = FakeDiscoveryPage()
            with patch.object(home.CdpPage, "open", return_value=fake_page):
                manifest = home.discover_batch_urls(
                    {
                        "creators": creators,
                        "existing_note_ids": [],
                        "videos_per_creator": 1,
                    },
                    timing_args(temp / "videos"),
                    discovery_path,
                )

            self.assertEqual(manifest["status"], "partial_security_stop")
            self.assertEqual(len(manifest["pending_downloads"]), 1)
            self.assertIn("xsec_token=valid-token", manifest["pending_downloads"][0]["signed_url"])
            self.assertEqual(manifest["failures"][0]["kind"], "security_stop")
            self.assertEqual(len(manifest["not_attempted_after_stop"]), 1)
            self.assertEqual(fake_page.profile_navigations, 2)

    def test_ordinary_extraction_failure_continues_to_next_creator(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            discovery_path = temp / "discovery.json"
            creators = [
                {
                    "key": "invalid_creator",
                    "name": "Invalid",
                    "url": "not-a-profile-url",
                },
                {
                    "key": "creator_a",
                    "name": "A",
                    "url": "https://www.xiaohongshu.com/user/profile/aaaaaaaaaaaaaaaa",
                    "user_id": "aaaaaaaaaaaaaaaa",
                },
            ]
            fake_page = FakeDiscoveryPage()
            with patch.object(home.CdpPage, "open", return_value=fake_page):
                manifest = home.discover_batch_urls(
                    {
                        "creators": creators,
                        "existing_note_ids": [],
                        "videos_per_creator": 1,
                    },
                    timing_args(temp / "videos"),
                    discovery_path,
                )

            self.assertEqual(manifest["status"], "partial")
            self.assertEqual(manifest["failures"][0]["kind"], "extraction_error")
            self.assertEqual(len(manifest["pending_downloads"]), 1)
            self.assertEqual(fake_page.profile_navigations, 1)


class PartialDownloadTests(unittest.TestCase):
    def test_metadata_only_persists_text_evidence_without_media_download(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            note_id = "6a5000010000000012345678"
            note_dir = temp / "creator_a" / note_id
            discovery_path = temp / "discovery.json"
            home.write_json(
                discovery_path,
                {
                    "status": "complete",
                    "started_at": "2026-07-26 10:00:00",
                    "creators": [{"key": "creator_a", "metadata_only": True}],
                    "pending_downloads": [
                        {
                            "creator": {"key": "creator_a", "metadata_only": True},
                            "index": 1,
                            "note_id": note_id,
                            "title": "同源视频标题",
                            "raw_text": "这是用于跨平台匹配的小红书卡片文案",
                            "signed_url": (
                                f"https://www.xiaohongshu.com/explore/{note_id}"
                                "?xsec_token=valid-token"
                            ),
                            "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "capture_source": "dom",
                            "note_dir": str(note_dir),
                            "selection_strategy": "video_marker_note_id_timestamp_desc",
                            "selected_profile_rank": 1,
                        }
                    ],
                    "skipped_existing": [],
                    "failures": [],
                    "not_attempted_after_stop": [],
                },
            )

            with patch.object(home, "run_resource_download") as download:
                manifest = home.run_batch_downloads(
                    discovery_path,
                    timing_args(temp / "videos"),
                    temp / "run.json",
                )

            download.assert_not_called()
            success = manifest["successes"][0]
            self.assertTrue(success["metadata_only"])
            self.assertIsNone(success["video_path"])
            self.assertIn(
                "这是用于跨平台匹配的小红书卡片文案",
                Path(success["content_path"]).read_text(encoding="utf-8"),
            )
            snapshot = home.read_json(Path(success["snapshot_file"]))
            self.assertNotIn("xsec_token", snapshot["note_url"])

    def test_partial_discovery_still_downloads_valid_pending_url(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            note_dir = temp / "creator_a" / "6a5000010000000012345678"
            note_dir.mkdir(parents=True)
            selection_file = note_dir / "selection.json"
            selection_file.write_text("{}", encoding="utf-8")
            discovery_path = temp / "discovery.json"
            home.write_json(
                discovery_path,
                {
                    "status": "partial_security_stop",
                    "started_at": "2026-07-14 19:00:00",
                    "creators": [{"key": "creator_a"}, {"key": "creator_b"}],
                    "pending_downloads": [
                        {
                            "creator": {"key": "creator_a", "metadata_only": False},
                            "index": 1,
                            "note_id": "6a5000010000000012345678",
                            "title": "测试视频",
                            "signed_url": "https://www.xiaohongshu.com/explore/6a5000010000000012345678?xsec_token=valid-token",
                            "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "capture_source": "dom",
                            "note_dir": str(note_dir),
                            "selection_file": str(selection_file),
                            "snapshot_file": str(note_dir / "note-snapshot.json"),
                            "content_path": str(note_dir / "note-content.txt"),
                            "selection_strategy": "video_marker_note_id_timestamp_desc",
                            "selected_profile_rank": 1,
                        }
                    ],
                    "skipped_existing": [],
                    "failures": [
                        {
                            "creator": {"key": "creator_b"},
                            "kind": "security_stop",
                            "error": "security verification",
                        }
                    ],
                    "not_attempted_after_stop": [],
                },
            )

            def fake_download(candidate, target_dir, creator_root, args):
                video_path = target_dir / "video.mp4"
                video_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
                resource_manifest = {
                    "status": "success",
                    "video": {"path": str(video_path), "looks_like_mp4": True},
                }
                home.write_json(target_dir / "manifest.json", resource_manifest)
                return {"returncode": 0, "manifest": resource_manifest}

            run_manifest_path = temp / "run.json"
            with patch.object(home, "run_resource_download", side_effect=fake_download) as download:
                manifest = home.run_batch_downloads(
                    discovery_path,
                    timing_args(temp / "videos"),
                    run_manifest_path,
                )

            download.assert_called_once()
            self.assertEqual(manifest["summary"]["downloaded"], 1)
            self.assertEqual(manifest["summary"]["failed_extraction"], 1)
            self.assertEqual(manifest["summary"]["failed_download"], 0)

    def test_download_failure_does_not_block_later_queued_url(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            discovery_path = temp / "discovery.json"
            pending = []
            for index, note_id in enumerate(
                ["6a5000010000000012345678", "6a5000020000000012345678"],
                start=1,
            ):
                note_dir = temp / f"creator_{index}" / note_id
                note_dir.mkdir(parents=True)
                selection_file = note_dir / "selection.json"
                selection_file.write_text("{}", encoding="utf-8")
                pending.append(
                    {
                        "creator": {"key": f"creator_{index}", "metadata_only": False},
                        "index": 1,
                        "note_id": note_id,
                        "title": f"测试视频{index}",
                        "signed_url": f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token=token-{index}",
                        "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "capture_source": "dom",
                        "note_dir": str(note_dir),
                        "selection_file": str(selection_file),
                        "snapshot_file": str(note_dir / "note-snapshot.json"),
                        "content_path": str(note_dir / "note-content.txt"),
                        "selection_strategy": "video_marker_note_id_timestamp_desc",
                        "selected_profile_rank": 1,
                    }
                )
            home.write_json(
                discovery_path,
                {
                    "status": "complete",
                    "started_at": "2026-07-14 19:00:00",
                    "creators": [item["creator"] for item in pending],
                    "pending_downloads": pending,
                    "skipped_existing": [],
                    "failures": [],
                    "not_attempted_after_stop": [],
                },
            )

            def fake_download(candidate, target_dir, creator_root, args):
                if candidate["note_id"].startswith("6a500001"):
                    raise RuntimeError("first download failed")
                video_path = target_dir / "video.mp4"
                video_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
                resource_manifest = {
                    "status": "success",
                    "video": {"path": str(video_path), "looks_like_mp4": True},
                }
                home.write_json(target_dir / "manifest.json", resource_manifest)
                return {"returncode": 0, "manifest": resource_manifest}

            run_manifest_path = temp / "run.json"
            with patch.object(home, "run_resource_download", side_effect=fake_download) as download:
                manifest = home.run_batch_downloads(
                    discovery_path,
                    timing_args(temp / "videos"),
                    run_manifest_path,
                )

            self.assertEqual(download.call_count, 2)
            self.assertEqual(manifest["summary"]["downloaded"], 1)
            self.assertEqual(manifest["summary"]["failed_download"], 1)


class HumanMouseTests(unittest.TestCase):
    def test_human_click_has_motion_hover_and_press_duration(self):
        class Page:
            def __init__(self):
                self.events = []
                self.waits = []

            def _send(self, method, params):
                self.events.append((method, params))

            def wait_for_timeout(self, timeout_ms):
                self.waits.append(timeout_ms)

        page = Page()
        mouse = cdp_page._CdpMouse(page)
        mouse.human_click(
            500,
            300,
            start_x=100,
            start_y=100,
            control_x=300,
            control_y=50,
            duration_ms=400,
            steps=4,
            hover_ms=500,
            press_ms=120,
        )
        event_types = [params["type"] for _, params in page.events]
        self.assertEqual(event_types.count("mouseMoved"), 5)
        self.assertEqual(event_types[-2:], ["mousePressed", "mouseReleased"])
        self.assertIn(500, page.waits)
        self.assertIn(120, page.waits)

    def test_click_created_security_target_stops_discovery(self):
        class Mouse:
            def human_click(self, *args, **kwargs):
                return None

        class Page:
            url = "https://www.xiaohongshu.com/user/profile/aaaaaaaaaaaaaaaa"
            mouse = Mouse()

            def __init__(self):
                self.target_calls = 0

            def activate(self):
                return None

            def body_text(self, *, timeout_ms=1500):
                return ""

            def evaluate(self, script, arg=None):
                if "scrollIntoView" in script:
                    return True
                if "getBoundingClientRect" in script:
                    return {"x": 500, "y": 300, "width": 1200, "height": 800}
                if "return out.sort" in script:
                    return []
                return []

            def target_infos(self):
                self.target_calls += 1
                base = [{"targetId": "profile", "url": self.url, "title": "主页"}]
                if self.target_calls >= 2:
                    base.append(
                        {
                            "targetId": "risk",
                            "url": "https://www.xiaohongshu.com/website-login/captcha",
                            "title": "Security Verification",
                        }
                    )
                return base

            def wait_for_timeout(self, timeout_ms):
                return None

            def close_target(self, target_id):
                return None

        candidate = {
            "note_id": "6a5000010000000012345678",
            "note_url": "https://www.xiaohongshu.com/explore/6a5000010000000012345678",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            args = timing_args(Path(temp_dir))
            with self.assertRaises(home.XhsSecurityStop):
                home.capture_signed_candidate_url(Page(), candidate, args, home.random.Random(7))


class BrowserPreflightTests(unittest.TestCase):
    def test_xiaohongshu_generic_preflight_is_disabled(self):
        result = {"steps": [], "failures": []}
        args = Namespace(browser_preflight=True, browser_preflight_timeout=120, stop_on_error=False)
        with patch.object(all_latest, "run_step") as run_step:
            self.assertTrue(all_latest.run_browser_preflight(result, args, "xiaohongshu"))

        run_step.assert_not_called()
        self.assertEqual(result["steps"], [])


class MainOrchestrationTests(unittest.TestCase):
    def test_main_orchestrator_invokes_skill_once_in_batch_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            args = Namespace(
                videos_per_creator=1,
                max_total_videos=None,
                limit=3,
                profile_order=False,
                dry_run=False,
                skill_timeout=10,
                profile_dwell_min_ms=0,
                profile_dwell_max_ms=0,
                creator_cooldown_min_ms=0,
                creator_cooldown_max_ms=0,
            )

            def fake_run(command, **kwargs):
                output_path = Path(command[command.index("--manifest-output") + 1])
                latest.write_json(
                    output_path,
                    {
                        "summary": {"pending_downloads": 0},
                        "successes": [],
                        "would_download": [],
                        "skipped_existing": [],
                        "failures": [],
                    },
                )
                return SimpleNamespace(returncode=0, stdout="{}", stderr="")

            creator = {
                "key": "creator_a",
                "name": "A",
                "url": "https://www.xiaohongshu.com/user/profile/aaaaaaaaaaaaaaaa",
                "collection_strategy": "",
            }
            with patch.object(latest, "MANIFEST_ROOT", temp), patch.object(
                latest.subprocess,
                "run",
                side_effect=fake_run,
            ) as run:
                latest.run_home_video_batch([creator], set(), temp / "videos", args)

            run.assert_called_once()
            command = run.call_args.args[0]
            self.assertIn("--batch-input", command)
            self.assertIn("--discovery-manifest-output", command)


if __name__ == "__main__":
    unittest.main()
