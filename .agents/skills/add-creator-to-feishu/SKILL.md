---
name: add-creator-to-feishu
description: Add Bilibili, Douyin, Xiaohongshu, or YouTube creator homepages to this project's Feishu Base 博主 table from only creator homepage URLs. Use when the user provides B站/抖音/小红书/YouTube creator homepage links, wants automatic profile parsing, dedupe, tracking-field population, and Feishu 博主 table writes.
---

# Add Creator To Feishu

Use this skill only in `E:\projects\codexProjects\AI博主爬取`.

The reusable entrypoint is:

```powershell
python .\add_creator_to_feishu.py
```

It reads `feishu-base-config.json`, inspects the real Feishu `博主` table fields, parses creator homepage URLs, dedupes by `平台 + 平台用户ID`, writes only the `博主` table, and records a manifest under `downloads/manifests/`.

## Safety Boundaries

- Do not print, export, persist, or ask the user to paste cookie plaintext.
- Do not download videos.
- Do not write the `视频` table, comments table, metric snapshot table, or task log table.
- Do not route this through `download_bili_following_latest.py`, `download_douyin_latest.py`, `sync_douyin_to_feishu.py`, or `enrich_douyin_feishu.py` except to read/reuse helper behavior.
- Always use `--dry-run` first unless the user explicitly asks for an immediate write.
- Keep `--max-creators` small for first runs.

## Supported Inputs

Use one or more URLs:

```powershell
python .\add_creator_to_feishu.py --url https://space.bilibili.com/28554995 --dry-run
python .\add_creator_to_feishu.py --url "https://www.douyin.com/user/<sec_uid>" --dry-run
python .\add_creator_to_feishu.py --url "https://www.xiaohongshu.com/user/profile/<user_id>" --dry-run
python .\add_creator_to_feishu.py --url "https://www.youtube.com/@danmartell" --dry-run
python .\add_creator_to_feishu.py --urls-file .\creator-urls.txt --dry-run --max-creators 5
```

Supported arguments:

- `--url`: repeatable creator homepage URL.
- `--urls-file`: one URL per line; blank lines and `#` comments are ignored.
- `--platform auto|bili|douyin|xiaohongshu|youtube`: default `auto`.
- `--dry-run`: parse and show intended writes without writing Feishu.
- `--overwrite`: update non-empty fields on existing creator rows.
- `--cross-platform-identity`: stable identity shared by the same creator's separate platform rows.
- `--collection-strategy 沿用原流程|下载媒体|仅采集数据`: optional media policy for the creator row.
- `--track` / `--no-track`: set continuous tracking; default `--track`.
- `--max-creators`: hard safety limit; default `10`.

## Field Behavior

All platforms:

- One `博主` row represents one platform account.
- Fill `博主名称`, `主页链接`, `平台用户ID`, `平台`, `是否持续跟踪`, `最近采集时间`.
- When supplied, fill `跨平台主体标识` and `视频采集策略`.
- `平台用户ID` stores Bilibili MID, Douyin SecUID, Xiaohongshu user ID, or YouTube Channel ID depending on `平台`.
- Use the same non-empty `跨平台主体标识` for one creator's Bilibili, Douyin, Xiaohongshu, and YouTube account rows. Do not merge those accounts into one row.
- Use `下载媒体` for the chosen primary media source and `仅采集数据` for Douyin, Xiaohongshu, or YouTube accounts that should only create platform-publication and metric records. Bilibili does not currently support `仅采集数据`.
- Historical fields such as `B站MID`, `抖音SecUID`, `小红书用户ID`, `抖音主页链接`, `小红书主页链接`, `抖音持续跟踪`, and `小红书持续跟踪` were migrated into the unified fields and removed from the Feishu schema.

Bilibili:

- Detect `space.bilibili.com/<mid>`.
- Fill `粉丝数显示` and `粉丝数数字` when the Bilibili card API returns reliable fan count.
- Deduplicate by `平台=B站 + 平台用户ID`.

Douyin:

- Detect `douyin.com/user/<sec_uid>`.
- Fill `粉丝数显示` and `粉丝数数字` when the rendered page exposes reliable fan count.
- Deduplicate by `平台=抖音 + 平台用户ID`.
- Parsing uses the shared local `web-access` CDP proxy at `http://127.0.0.1:3456` by default, through `download_douyin_latest.py` helpers.
- Do not auto-start a new direct Chrome CDP bridge for normal runs. A new direct debugging client can trigger Chrome's remote-debugging authorization prompt. Only use `DOUYIN_ALLOW_DIRECT_CDP=1` when the user intentionally accepts a one-off direct fallback.
- If Chrome remote debugging, login state, captcha, or platform risk control blocks the page, report the failure from the script; do not save cookies or silently create an incomplete row.

Xiaohongshu:

- Detect `xiaohongshu.com/user/profile/<user_id>`.
- Normalize the homepage to `https://www.xiaohongshu.com/user/profile/<user_id>` and do not persist `xsec_token`.
- Fill `粉丝数显示` / `粉丝数数字` and `小红书获赞收藏数显示` / `小红书获赞收藏数数字` only when the rendered page exposes reliable values.
- Deduplicate by `平台=小红书 + 平台用户ID`.
- Parsing uses the shared local `web-access` CDP proxy at `http://127.0.0.1:3456`. It does not save cookies or start a separate direct Chrome bridge.
- If login, captcha, risk control, or page-structure changes prevent nickname extraction, fail clearly and do not create an incomplete row.

YouTube:

- Accept channel homepages in `youtube.com/@<handle>`, `youtube.com/channel/<channel_id>`, `youtube.com/c/<name>`, or `youtube.com/user/<name>` form. An optional trailing `/videos` is accepted.
- Do not treat `youtube.com/watch`, `youtu.be/<video_id>`, playlist, Shorts, or individual video URLs as creator homepages.
- Parse channel metadata with `yt-dlp --js-runtimes node` and resolve the account to its stable `UC...` Channel ID.
- Normalize `主页链接` to `https://www.youtube.com/channel/<channel_id>` so handle changes do not break identity.
- Fill `粉丝数显示` and `粉丝数数字` when `channel_follower_count` is available.
- Deduplicate by `平台=YouTube + 平台用户ID=<channel_id>`.
- Install the pinned downloader dependencies with `python -m pip install -r .\requirements-youtube.txt`; Node.js must be available to `yt-dlp`.
- If `yt-dlp`, Node.js, `yt-dlp-ejs`, stable Channel ID, or channel name is unavailable, fail clearly and do not create an incomplete row.

## Dedupe And Updates

Default behavior:

1. Match rows by `平台 + 平台用户ID`.
2. If no ID match exists, allow exact-name merge only when the existing row lacks a platform and platform ID; record the merge basis in the manifest.
3. If a matching row exists, only fill empty fields by default.
4. Use `--overwrite` only when the user wants parsed values to replace existing non-empty cells.
5. Never create a duplicate row for the same platform ID.

The manifest includes `parsed`, `created`, `updated`, `skipped`, `failed`, `field_sources`, `record_id`, `dedupe_basis`, and error summaries.

## Normal Workflow

1. Work from the project root:

```powershell
Set-Location 'E:\projects\codexProjects\AI博主爬取'
```

2. Check syntax after edits:

```powershell
python -m py_compile .\add_creator_to_feishu.py
```

3. For YouTube, verify the pinned runtime before parsing:

```powershell
python -m pip install -r .\requirements-youtube.txt
yt-dlp --version
node --version
python -m pip show yt-dlp-ejs
```

4. Dry-run one URL:

```powershell
python .\add_creator_to_feishu.py --url "https://www.youtube.com/@danmartell" --dry-run --max-creators 1
```

For cross-platform onboarding, pass the identity and strategy explicitly:

```powershell
python .\add_creator_to_feishu.py --url "https://space.bilibili.com/<mid>" --cross-platform-identity "creator_key" --collection-strategy "下载媒体" --dry-run --max-creators 1
python .\add_creator_to_feishu.py --url "https://www.douyin.com/user/<sec_uid>" --cross-platform-identity "creator_key" --collection-strategy "仅采集数据" --dry-run --max-creators 1
python .\add_creator_to_feishu.py --url "https://www.xiaohongshu.com/user/profile/<user_id>" --cross-platform-identity "creator_key" --collection-strategy "仅采集数据" --dry-run --max-creators 1
```

5. Write a single verified URL:

```powershell
python .\add_creator_to_feishu.py --url "https://www.youtube.com/@danmartell" --max-creators 1
```

6. Read back the creator row with `lark-cli base +record-list` using the real `base_token` and `creators.table_id` from `feishu-base-config.json`. Verify `平台=YouTube`, the stable Channel ID, the canonical `/channel/<channel_id>` homepage, tracking state, and any returned follower count.

For cross-platform onboarding, also verify `跨平台主体标识` and `视频采集策略`. Separate platform accounts must remain separate creator rows.

7. Run the same URL again. The result must be `skipped` with `dedupe_basis=platform_user_id`; it must not create a second creator row.

## Known Failure Modes

- Missing Feishu fields: the script fails with the missing field names after `+field-list`; do not guess field types.
- Douyin CDP unavailable: the script fails with a CDP/login/captcha/remote-debugging message and writes the failure to the manifest. First restore or authorize the shared `web-access` proxy; do not repeatedly start new direct bridge processes.
- Douyin static HTML is not enough: a raw request can return a shell page without nickname/fan data, so do not treat that as successful parsing.
- Xiaohongshu CDP unavailable or blocked: the script fails with a login/captcha/risk-control/CDP message and writes the failure to the manifest. Restore the shared `web-access` proxy or browser login state; do not export cookies.
- YouTube extractor/runtime failure: update the pinned packages from `requirements-youtube.txt`, confirm `yt-dlp --version`, `node --version`, and `python -m pip show yt-dlp-ejs`, then rerun the dry-run. Do not fall back to scraping rendered channel HTML or save a handle as `平台用户ID`.
- YouTube metadata without a stable Channel ID or channel name is an invalid parse. The script must fail and record the error in the manifest instead of writing a partial row.
