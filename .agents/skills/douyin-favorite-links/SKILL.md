---
name: douyin-favorite-links
description: Extract Douyin favorite or visible user-page video URLs into a local manifest. Use when the input is a Douyin user profile, favorites, likes, collection, or similar page and the task is only to identify video URLs/aweme IDs for later download by existing Douyin download skills or project scripts.
---

# Douyin Favorite Links

## Scope

Use this skill only to extract Douyin video links. It does not download media, sync Feishu, transcribe audio, or write the project `视频` table.

The script opens the supplied page in the logged-in Chrome session through the shared `web-access` CDP proxy, scrolls the page, collects visible `/video/<aweme_id>` anchors, deduplicates them, and writes a manifest.

## Command

Run from `E:\projects\codexProjects\AI博主爬取`:

```powershell
python .agents\skills\douyin-favorite-links\scripts\extract_douyin_favorite_links.py "https://www.douyin.com/user/SEC_UID" --limit 20
```

Useful options:

```powershell
python .agents\skills\douyin-favorite-links\scripts\extract_douyin_favorite_links.py "DOUYIN_PAGE_URL" --limit 50 --scroll-rounds 8 --output downloads\manifests\douyin-favorite-links.json
```

## Output

The manifest contains:

- `platform: "douyin"`
- `items[].platform_item_id`: aweme id
- `items[].item_url`: canonical `https://www.douyin.com/video/<aweme_id>`
- `items[].title`, `author_name`, `rank`, and source metadata when visible

Use `downloads/manifests/*-douyin-favorite-links.json` as the input list for later download planning. Do not paste or commit manifests if `--keep-sensitive-url-params` was used.

## Notes

- Chrome and the shared `web-access` proxy must already be connected at `http://127.0.0.1:3456`.
- If Douyin shows login, CAPTCHA, security verification, or an empty page, stop and report the manifest/error. Do not retry-loop.
- For full Feishu 收藏 table orchestration, use `favorites-runner` instead of calling this skill for each row manually.
