---
name: bilibili-favorite-links
description: Extract Bilibili favorite-folder or visible collection-page video URLs into a local manifest. Use when the input is a Bilibili favorites/media-list/favlist page or any page that exposes BV video cards, and the task is only to identify BVID/video URLs for later download by existing Bilibili download skills or project scripts.
---

# Bilibili Favorite Links

## Scope

Use this skill only to extract Bilibili video links from a favorites or collection page. It does not download media, sync Feishu, fetch comments, or write the project `视频` table.

The script opens the supplied page in the logged-in Chrome session through the shared `web-access` CDP proxy, scrolls the page, collects visible `/video/BV...` anchors, deduplicates them, and writes a manifest.

## Command

Run from `E:\projects\codexProjects\AI博主爬取`:

```powershell
python .agents\skills\bilibili-favorite-links\scripts\extract_bilibili_favorite_links.py "https://space.bilibili.com/USER_ID/favlist" --limit 20
```

Useful options:

```powershell
python .agents\skills\bilibili-favorite-links\scripts\extract_bilibili_favorite_links.py "BILIBILI_FAVORITE_URL" --limit 50 --scroll-rounds 8 --output downloads\manifests\bilibili-favorite-links.json
```

## Output

The manifest contains:

- `platform: "bilibili"`
- `items[].platform_item_id`: BVID
- `items[].item_url`: canonical `https://www.bilibili.com/video/<BVID>/`
- `items[].title`, `author_name`, `rank`, and source metadata when visible

Use `downloads/manifests/*-bilibili-favorite-links.json` as the input list for later download planning.

## Notes

- Chrome and the shared `web-access` proxy must already be connected at `http://127.0.0.1:3456`.
- Bilibili users can have multiple favorite folders. Prefer a concrete favorite-folder URL over a broad user homepage when possible.
- For full Feishu 收藏 table orchestration, use `favorites-runner` instead of calling this skill for each row manually.
