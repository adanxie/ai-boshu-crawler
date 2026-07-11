import sys
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(ROOT))

import download_all_platform_latest
import download_home_videos
import download_xiaohongshu_latest


class ProfileLimitDefaultTests(unittest.TestCase):
    def test_home_skill_default_is_three(self):
        with patch.object(sys, "argv", ["download_home_videos.py", "5d4e1f9b0000000012026818"]):
            self.assertEqual(download_home_videos.parse_args().profile_limit, 3)

    def test_xiaohongshu_main_default_is_three(self):
        with patch.object(sys, "argv", ["download_xiaohongshu_latest.py"]):
            self.assertEqual(download_xiaohongshu_latest.parse_args().limit, 3)

    def test_all_platform_orchestrator_default_is_three(self):
        with patch.object(sys, "argv", ["download_all_platform_latest.py"]):
            self.assertEqual(download_all_platform_latest.parse_args().xiaohongshu_profile_limit, 3)


if __name__ == "__main__":
    unittest.main()
