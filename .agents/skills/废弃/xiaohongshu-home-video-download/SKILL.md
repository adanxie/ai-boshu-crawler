---
name: xiaohongshu-home-video-download
description: Download the latest video note from a Xiaohongshu profile, save media files, and write a sanitized note snapshot.
---

# Xiaohongshu Home Video Download

Use this skill when the user gives a Xiaohongshu profile URL or user id and wants the newest video note downloaded, including a data snapshot with title, content, tags, metrics, and local media paths.

## Preconditions

- Run `opencli doctor -v` first when the environment has not been checked in the current session.
- The Xiaohongshu OpenCLI adapter must be available: `opencli xiaohongshu user`, `opencli xiaohongshu note`, and `opencli xiaohongshu download`.
- A profile listing must return a signed note URL. Do not print or persist raw `xsec_token`; pass it only as a command argument.
- If the profile page shows `Security Verification` or `Request too frequent`, pause and let the user wait or solve the verification before retrying. The profile adapter can return `Malformed Xiaohongshu user snapshot: user store was not found` in this state.

## Quick Command

```powershell
node ".agents\skills\xiaohongshu-home-video-download\scripts\download-home-video.mjs" "https://www.xiaohongshu.com/user/profile/USER_ID" --output ".tmp\xhs-download"
```

## Chrome Plugin Producer

For the daily automation path, prefer the Codex Chrome plugin helper instead of the OpenCLI `download-home-video.mjs` path. OpenCLI can still be used for manual checks or fallback, but it is not the preferred unattended Xiaohongshu latest-video downloader because profile pages can fall into `Security Verification` / `Request too frequent` states where `window.__INITIAL_STATE__.user` is unavailable.

When the user explicitly asks to use the Chrome plugin, or when the daily workflow needs Xiaohongshu video downloads, first export the tracked creator list:

```powershell
python .\download_xiaohongshu_latest.py --from-feishu --export-creators downloads\manifests\xhs-creators.json
```

Then use that creator list with the Chrome helper:

```js
var fs = await import("node:fs");
var { collectXiaohongshuChromeVideoManifest } = await import("file:///E:/projects/codexProjects/AI%E5%8D%9A%E4%B8%BB%E7%88%AC%E5%8F%96/.agents/skills/xiaohongshu-home-video-download/scripts/xiaohongshu_chrome_video_helper.mjs");
var creatorPayload = JSON.parse(await fs.promises.readFile("E:/projects/codexProjects/AI博主爬取/downloads/manifests/xhs-creators.json", "utf8"));
var tab = await browser.tabs.new();
var result = await collectXiaohongshuChromeVideoManifest({
  tab,
  creators: creatorPayload.creators,
  limit: 1,
  outputRoot: "E:/projects/codexProjects/AI博主爬取/downloads/xiaohongshu-chrome",
  outputPath: "E:/projects/codexProjects/AI博主爬取/downloads/manifests/xhs-chrome-video.json",
  downloadMedia: true
});
await browser.tabs.finalize({ keep: [] });
```

This path opens the normal profile/note pages in Chrome, selects video notes by note-id timestamp, captures video resources from the page, and writes a sanitized `note-snapshot.json`. It must stop and report `Security Verification` or request-frequency protection. It must not print, persist, or report raw `xsec_token`, cookies, or signed note URLs; final reports should use manifest paths and local file paths.

After a successful Chrome helper run, convert the Chrome manifest into the normal latest-download manifest shape with:

```powershell
python .\download_xiaohongshu_latest.py --from-feishu --external-browser-manifest <xhs-chrome-video.json> --manifest-output <latest-download.json>
```

The all-platform orchestrator can consume the same Chrome manifest:

```powershell
python .\download_all_platform_latest.py --platform xiaohongshu --xiaohongshu-external-browser-manifest <xhs-chrome-video.json>
```

Then the existing Feishu sync can continue unchanged:

```powershell
python .\sync_xiaohongshu_to_feishu.py --manifest <latest-download.json>
```

To download comments after the video and snapshot:

```powershell
node ".agents\skills\xiaohongshu-home-video-download\scripts\download-home-video.mjs" "https://www.xiaohongshu.com/user/profile/USER_ID" --output ".tmp\xhs-download" --include-comments
```

## Options

- `--output <dir>`: output root, default `.tmp/xhs-download`.
- `--index <n>`: select the nth video after sorting, default `1`.
- `--limit <n>`: number of profile notes to inspect, default `20`.
- `--profile-order`: use the raw profile order. By default the script sorts video notes by the timestamp inferred from the note id, so pinned older videos do not count as latest.
- `--include-comments`: after media download, invoke the companion comments skill script.
- `--skip-download`: write the note snapshot without downloading media; use only for validation.

## Workflow

1. Verify OpenCLI health with `opencli doctor -v` if needed.
2. Run `opencli xiaohongshu user <profile-url-or-user-id> --limit <n> -f json`.
3. Pick notes whose `type` is `video`.
4. By default, sort video notes by the timestamp inferred from the first 8 hex characters of the note id, descending. This avoids treating pinned older videos as the latest note.
5. If `--profile-order` is set, keep the raw profile order instead.
6. Run `opencli xiaohongshu download <signed-note-url> --output <output-root> -f json`.
7. Run `opencli xiaohongshu note <signed-note-url> -f json`.
8. Write `<output-root>/<note-id>/note-snapshot.json` with sanitized note URL, title, content, author, tags, metrics, local file list, selection strategy, inferred creation time, and candidate ranking.
9. If `--include-comments` is set, call the companion `xiaohongshu-video-comments-download` script with the same signed note URL.

## Expected Output

For note `6468db81000000001300f058` under the default output root:

```text
.tmp/xhs-download/6468db81000000001300f058/
  6468db81000000001300f058_1.mp4
  6468db81000000001300f058_2.jpg
  note-snapshot.json
```

If comments are included, the folder also contains `comments.json`, `comments-full.json`, and optional `comment-images/`.

## Notes

- `opencli xiaohongshu download` needs the signed note URL from the profile result or an `xhslink` short URL. A bare note id is usually not enough for media download.
- Xiaohongshu profile order may put pinned notes first. Treat "latest" as newest inferred note creation time unless the user explicitly asks for the first profile item.
- Keep comments as a separate concern unless the user asks for them or passes `--include-comments`; this keeps the fast media path independent from the browser-driven full-comment path.
