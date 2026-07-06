# Output Contract

The helper writes a JSON object that `download_douyin_latest.py --external-browser-manifest` can consume.

## Creator Input

Pass `creators` as an array. Each item should include:

```json
{
  "key": "feishu_recvxxxx",
  "name": "Creator name",
  "url": "https://www.douyin.com/user/MS4wLjAB...",
  "record_id": "recvxxxx",
  "sec_uid": "MS4wLjAB..."
}
```

`key`, `record_id`, `sec_uid`, and `url` are used for matching. At minimum, `key` and `url` are required.

## Manifest Output

```json
{
  "platform": "douyin",
  "source": "chrome_plugin",
  "generated_at": "2026-06-29T00:00:00.000Z",
  "parsed": [
    {
      "creator": { "key": "feishu_recvxxxx", "url": "https://www.douyin.com/user/..." },
      "page_url": "https://www.douyin.com/user/...",
      "page_title": "creator page title",
      "candidates": [
        {
          "rank": 1,
          "aweme_id": "7650000000000000000",
          "video_url": "https://www.douyin.com/video/7650000000000000000",
          "title": "card title",
          "raw_text": "visible card text",
          "cover_url": "https://...",
          "is_pinned": false,
          "source": "chrome_anchor"
        }
      ],
      "selected": [
        {
          "rank": 1,
          "aweme_id": "7650000000000000000",
          "video_url": "https://www.douyin.com/video/7650000000000000000",
          "title": "video title",
          "raw_text": "visible card text",
          "cover_url": "https://...",
          "is_pinned": false,
          "selection_reason": "first_visible_no_pin_marker",
          "page_metadata": {
            "page_url": "https://www.douyin.com/video/7650000000000000000",
            "title": "video title",
            "description": "page description",
            "cover_url": "https://..."
          },
          "stream_info": {
            "mode": "chrome_plugin_network",
            "video_url": "https://...douyinvod.com/....mp4",
            "audio_url": null,
            "media_resources": []
          }
        }
      ]
    }
  ],
  "summary": {
    "creators": 1,
    "selected": 1,
    "with_stream": 1,
    "failures": 0
  }
}
```

## Validation

- `parsed` must be a list.
- Each matched entry must include `creator`, `candidates`, and `selected`.
- Each selected video must include `aweme_id` or a `video_url` containing `/video/<id>`.
- To avoid the downloader falling back to internal CDP parsing, each selected video should include `stream_info.video_url`.
- If `stream_info.video_url` is missing, record the failure in the manifest and report it; do not invent media URLs.
- Use the manifest promptly for the downloader. Do not commit it or paste its CDN/cover URLs into chat, because those URLs can carry temporary signature parameters.
