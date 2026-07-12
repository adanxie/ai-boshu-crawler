from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any


RESULT_PREFIX = "XHS_METRIC_RESULT="


def redact(value: Any) -> str:
    return re.sub(r"(xsec_token=)[^&\s]+", r"\1<redacted>", str(value or ""))


def count_or_none(value: Any) -> int | None:
    if value in (None, "", "-1", -1):
        return None
    text = str(value).strip().replace(",", "")
    if not re.fullmatch(r"\d+", text):
        raise ValueError(f"Unexpected Xiaohongshu metric value: {value!r}")
    return int(text)


async def fetch(url: str) -> dict[str, Any]:
    downloader_dir = Path(
        os.environ.get("XHS_DOWNLOADER_DIR") or r"E:\projects\codexProjects\test\XHS-Downloader"
    ).resolve()
    if not downloader_dir.joinpath("source", "__init__.py").is_file():
        raise FileNotFoundError(f"XHS-Downloader source not found: {downloader_dir}")
    sys.path.insert(0, str(downloader_dir))
    from source import XHS

    capture = io.StringIO()
    with redirect_stdout(capture), redirect_stderr(capture):
        async with XHS(
            work_path=str(downloader_dir),
            download_record=False,
            record_data=False,
            image_download=False,
            video_download=False,
            live_download=False,
            max_retry=1,
            timeout=15,
        ) as client:
            detail = await client.extract(url, download=False)
    if not isinstance(detail, dict) or not detail:
        raise RuntimeError("XHS-Downloader returned no note detail")
    return {
        "note_id": str(detail.get("作品ID") or ""),
        "metrics": {
            "点赞量": count_or_none(detail.get("点赞数量")),
            "收藏数": count_or_none(detail.get("收藏数量")),
            "评论数": count_or_none(detail.get("评论数量")),
            "分享数": count_or_none(detail.get("分享数量")),
        },
    }


def main() -> None:
    url = sys.stdin.readline().strip()
    if not re.match(r"https://www\.xiaohongshu\.com/(?:explore|discovery/item)/", url):
        raise RuntimeError("A tokenized Xiaohongshu note URL is required on stdin")
    try:
        result = asyncio.run(fetch(url))
    except Exception as exc:
        raise RuntimeError(redact(exc)) from exc
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
