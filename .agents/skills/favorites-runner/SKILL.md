---
name: favorites-runner
description: Run the AI博主爬取 Feishu 收藏 table orchestration layer. Use when the task is to read enabled favorite-source rows, call the Bilibili/Douyin/Xiaohongshu favorite-link extractors, dedupe against the existing Feishu 视频 table, write manifests, optionally write extraction status back to 收藏 rows, produce a download plan for existing platform download skills, then sync downloaded favorite items into the 视频 table and link them back to 收藏 rows.
---

# Favorites Runner

## Scope

Use this skill for the project-level 收藏 table workflow in `E:\projects\codexProjects\AI博主爬取`.

The runner coordinates extraction first. It does not directly batch-download media by default because the existing daily Bilibili/Douyin/Xiaohongshu scripts start from tracked creator homepages and can expand scope beyond a single 收藏 row. The runner writes a download plan that can be handed to the existing single-URL platform download skills.

After downloads finish, run `sync_favorites_to_feishu.py` so favorite-sourced videos enter the normal `视频` table instead of staying only as local files. The sync script ensures `收藏.关联视频` and `视频.关联收藏` exist, then writes or updates `视频` rows by `平台 + 平台视频ID`.

## Feishu Table

The runner resolves the table in this order:

1. `feishu-base-config.json` -> `tables.favorites.table_id`
2. a Feishu Base table named `收藏`

Supported read fields:

- `平台`
- one of `收藏夹链接`, `收藏链接`, `主页链接`, `链接`
- optional `名称` or `收藏名称`
- optional `是否启用`, `是否持续跟踪`, or `启用`
- optional `每次提取数量`, `每次最多提取数`, or `提取数量`
- optional `内容类型`, `备注`

Supported write-back fields, only when present:

- `最近提取时间` or `最近采集时间`
- `提取状态` or `采集状态`
- `提取数量` or `采集数量`
- `新增待下载数量`
- `提取Manifest路径`, `Manifest路径`, or `manifest路径`
- `错误信息` or `失败原因`

## Command

Dry-run without Feishu status write-back:

```powershell
python .\download_favorites_from_feishu.py --dry-run --max-sources 1
```

Run all enabled 收藏 rows and write status back where fields exist:

```powershell
python .\download_favorites_from_feishu.py --limit 20
```

Sync downloaded favorite items into the Feishu `视频` table and link them back to 收藏 rows:

```powershell
python .\sync_favorites_to_feishu.py --favorites-manifest .\downloads\manifests\<timestamp>-favorites-run.json --download-manifest .\downloads\manifests\<timestamp>-favorites-download-run.json --only-downloaded
```

Only one platform:

```powershell
python .\download_favorites_from_feishu.py --platform xiaohongshu --limit 20
```

## Outputs

The combined run manifest is written to:

```text
downloads/manifests/<timestamp>-favorites-run.json
```

It contains:

- `sources[]`: processed 收藏 rows
- `items[]`: all unique extracted items
- `new_items[]`: items not already present in Feishu `视频` by `平台 + 平台视频ID`
- `skipped_existing[]`: items already in Feishu
- `source_manifests[]`: per-row extraction manifests
- `download_plan[]`: commands for existing single-URL platform download helpers

The sync manifest is written to:

```text
downloads/manifests/<timestamp>-favorites-feishu-sync.json
```

It contains:

- `schema_changes[]`: created 收藏/视频 link fields, if any
- `created_videos[]`: new `视频` record IDs
- `updated_videos[]`: existing `视频` rows linked or backfilled
- `favorite_updates[]`: 收藏 rows linked to video record IDs

## Rules

- Keep Bilibili, Douyin, and Xiaohongshu extraction isolated; failures in one source should be recorded without changing other source manifests.
- Do not print, export, or persist cookies.
- Do not paste manifests with signed URLs into chat. Use `--keep-sensitive-url-params` only for local short-lived handoff.
- Run with `--dry-run` first after changing table fields or adding a new platform source.
