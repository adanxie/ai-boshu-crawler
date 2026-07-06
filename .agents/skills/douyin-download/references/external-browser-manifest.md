# External browser manifest

`download_douyin_latest.py --external-browser-manifest <json>` lets an external browser backend, such as the Codex Chrome plugin, do the unstable page work first. The Python script then downloads, transcribes, and writes the normal manifest without opening Douyin pages through the local CDP proxy for matched videos.

## Shape

The file should be a JSON object with a `parsed`, `creators`, or `results` array. Each entry is matched to the loaded creator list by `creator.key`, `creator.record_id`, `creator.sec_uid`, or `creator.url`.

```json
{
  "platform": "douyin",
  "source": "chrome_plugin",
  "parsed": [
    {
      "creator": {
        "key": "feishu_recvxxxx",
        "record_id": "recvxxxx",
        "sec_uid": "MS4wLjAB...",
        "url": "https://www.douyin.com/user/MS4wLjAB..."
      },
      "page_url": "https://www.douyin.com/user/MS4wLjAB...",
      "page_title": "creator page title",
      "selected": [
        {
          "aweme_id": "7650000000000000000",
          "video_url": "https://www.douyin.com/video/7650000000000000000",
          "title": "video title",
          "raw_text": "optional card text",
          "cover_url": "https://...",
          "page_metadata": {
            "page_url": "https://www.douyin.com/video/7650000000000000000",
            "title": "video title",
            "description": "optional page description",
            "cover_url": "https://..."
          },
          "stream_info": {
            "mode": "currentSrc",
            "video_url": "https://...douyinvod.com/....mp4",
            "audio_url": null,
            "media_resources": []
          }
        }
      ]
    }
  ]
}
```

## Required fields

- `creator`: enough identity to match one loaded creator.
- `selected[].aweme_id` or a `selected[].video_url` containing `/video/<aweme_id>`.
- `selected[].stream_info.video_url` or `selected[].media_url` / `cdn_url` / `current_src` / `video_current_src`.

If the stream URL is missing, the Python script can still fall back to its internal CDP video-page parser, but that reintroduces the local proxy dependency.

## Command

```powershell
python .\download_douyin_latest.py --from-feishu --videos-per-creator 1 --external-browser-manifest downloads\manifests\douyin-chrome-browser-results.json --transcribe --model large-v3-turbo --device cuda
```

