from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import postprocess_platform_videos as postprocess


class MediaPartDiscoveryTests(unittest.TestCase):
    def test_canonical_video_excludes_source_download_copy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            canonical = root / "video.mp4"
            source_copy = root / "source_download" / "original.mp4"
            canonical.write_bytes(b"canonical-video")
            source_copy.parent.mkdir(parents=True)
            source_copy.write_bytes(b"canonical-video")
            metadata = root / "metadata.json"
            metadata.write_text(json.dumps({}), encoding="utf-8")

            parts = postprocess.find_media_parts(
                {
                    "元数据文件路径": str(metadata),
                    "视频文件路径": str(canonical),
                }
            )

            self.assertEqual([path.resolve() for path in parts], [canonical.resolve()])

    def test_source_download_remains_fallback_without_canonical_video(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_video = root / "source_download" / "original.mp4"
            source_video.parent.mkdir(parents=True)
            source_video.write_bytes(b"source-video")
            metadata = root / "metadata.json"
            metadata.write_text(json.dumps({}), encoding="utf-8")

            parts = postprocess.find_media_parts(
                {
                    "元数据文件路径": str(metadata),
                    "视频文件路径": "",
                }
            )

            self.assertEqual([path.resolve() for path in parts], [source_video.resolve()])


if __name__ == "__main__":
    unittest.main()
