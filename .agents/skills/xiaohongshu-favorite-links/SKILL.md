---
name: xiaohongshu-favorite-links
description: Extract Xiaohongshu/RedNote favorite, liked, collection, or visible note-card URLs into a local manifest. Use when the input is a Xiaohongshu profile/favorites/collection page and the task is only to identify note URLs/note IDs for later download by xhs-video-resource-download or the project Xiaohongshu workflow.
---

# Xiaohongshu Favorite Links

## Scope

Use this skill only to extract Xiaohongshu note links. It does not download media, sync Feishu, fetch comments, or write the project `视频` table.

The script opens the supplied page in the logged-in Chrome session through the shared `web-access` CDP proxy, scrolls the page, collects visible `/explore/<note_id>` and `/discovery/item/<note_id>` anchors, deduplicates them, and writes a manifest.

## Command

Run from `E:\projects\codexProjects\AI博主爬取`:

```powershell
python .agents\skills\xiaohongshu-favorite-links\scripts\extract_xiaohongshu_favorite_links.py "https://www.xiaohongshu.com/user/profile/USER_ID" --limit 20
```

Useful options:

```powershell
python .agents\skills\xiaohongshu-favorite-links\scripts\extract_xiaohongshu_favorite_links.py "XHS_FAVORITE_URL" --limit 50 --scroll-rounds 8 --output downloads\manifests\xiaohongshu-favorite-links.json
```

## Output

The manifest contains:

- `platform: "xiaohongshu"`
- `items[].platform_item_id`: note id
- `items[].item_url`: sanitized note URL
- `items[].item_type`: `video` when visible text indicates a video, otherwise `note`
- `items[].title`, `author_name`, `rank`, and source metadata when visible

By default the manifest removes `xsec_token` and other token-like query parameters. Use `--keep-sensitive-url-params` only for a local short-lived handoff and never paste or commit that manifest.

## Notes

- Chrome and the shared `web-access` proxy must already be connected at `http://127.0.0.1:3456`.
- Xiaohongshu may show security verification or request-frequency blocks. Stop and report the failure instead of retry-looping.
- For full Feishu 收藏 table orchestration, use `favorites-runner` instead of calling this skill for each row manually.
