---
name: xiaohongshu-video-comments-download
description: Download full Xiaohongshu video-note comments with browser scrolling, reply expansion, image saving, and snapshot updates.
---

# Xiaohongshu Video Comments Download

Use this skill when the user wants all comments for a Xiaohongshu video note, including replies and comment images. Prefer this browser-driven workflow over `opencli xiaohongshu comments` when the user asks for full comments, because the adapter comment command is limited and may return only a subset.

## Preconditions

- Run `opencli doctor -v` first when the environment has not been checked in the current session.
- Use a signed note URL from `opencli xiaohongshu user` or an `xhslink` short URL. A bare note id is not enough for the web comment API because requests need the page's signed context.
- Keep raw `xsec_token` transient. Do not write raw signed URLs into snapshots or comment exports.
- This skill defaults to conservative pacing. Do not disable cooldown or lower delays unless the user explicitly accepts the extra risk.
- If the page shows security verification or request-frequency protection, stop immediately and retry later.

## Quick Command

```powershell
node ".agents\skills\xiaohongshu-video-comments-download\scripts\download-video-comments.mjs" "https://www.xiaohongshu.com/explore/NOTE_ID?xsec_token=..." --output ".tmp\xhs-download"
```

## Chrome Plugin Producer

When the user explicitly asks to try the Codex Chrome plugin instead of OpenCLI browser sessions, use:

```js
var { collectXiaohongshuCommentsWithChrome } = await import("file:///E:/projects/codexProjects/AI%E5%8D%9A%E4%B8%BB%E7%88%AC%E5%8F%96/.agents/skills/xiaohongshu-video-comments-download/scripts/xiaohongshu_chrome_comments_helper.mjs");
var tab = await browser.tabs.new();
var result = await collectXiaohongshuCommentsWithChrome({
  tab,
  notes: ["https://www.xiaohongshu.com/explore/NOTE_ID"],
  outputDir: "E:/projects/codexProjects/AI博主爬取/downloads/xiaohongshu-comments-chrome",
  maxScrollRounds: 28,
  maxReplyRounds: 14
});
await browser.tabs.finalize({ keep: [] });
```

This helper is a DOM-visible extraction path: it scrolls the real `.note-scroller`, expands visible reply buttons, and writes local `comments.json`, `comments-full.json`, and a manifest. It does not replay signed Xiaohongshu comment APIs. Stop immediately if Chrome shows security verification or request-frequency protection.

## Options

- `--output <dir>`: output root, default `.tmp/xhs-download`.
- `--session <name>`: browser session name; default is generated from the note id.
- `--note-id <id>`: use when the URL does not contain a parseable note id.
- `--cooldown-ms <n>`: wait between comment runs, default `120000`.
- `--scroll-delay-ms <n>`: delay after each comment scroll, default `3500`.
- `--reply-delay-ms <n>`: delay after each reply expansion click, default `900`.
- `--image-delay-ms <n>`: delay between comment image downloads, default `1000`.
- `--max-scroll-rounds <n>`: maximum comment scroll rounds, default `28`.
- `--max-reply-rounds <n>`: maximum reply expansion rounds, default `14`.
- `--fetch-first-page-api`: perform an extra page-context API fetch for first-page fields. Off by default to reduce request surface.
- `--no-images`: skip downloading comment pictures.
- `--keep-session`: leave the OpenCLI browser session open for manual inspection.

## Workflow

1. Apply the local cooldown recorded at `<output>/.xhs-comments-rate-limit.json`.
2. Open the signed note URL in an OpenCLI browser session.
3. Stop if the page reports security verification or request-frequency protection.
4. Wait for `.parent-comment` to appear.
5. Run `opencli browser <session> network --filter comments` to persist comment network entries.
6. Scroll the real `.note-scroller` element with the configured delay until the visible top-level comments stop growing or the page shows the end marker.
7. Expand reply controls such as the Xiaohongshu "expand N replies" and "expand more replies" buttons with the configured click delay.
8. Extract comment rows from DOM nodes whose ids start with `comment-`.
9. Run `opencli browser <session> network --filter comments` again and merge raw API records from `C:\Users\PC\.opencli\cache\browser-network\<session>.json`.
10. Download comment images into `comment-images/` unless `--no-images` is set, with image-delay pacing.
11. Write `comments.json`, `comments-full.json`, and update `note-snapshot.json` if it exists.

## Expected Output

```text
.tmp/xhs-download/<note-id>/
  comments.json
  comments-full.json
  note-snapshot.json
  comment-images/
```

`comments.json` is the normalized full export. `comments-full.json` includes the same comments plus a `meta` block with DOM count, API match count, top-level count, reply count, and image download count.

The `meta` block also records the pacing parameters used for the run: cooldown, scroll delay, reply delay, image delay, and max rounds.

## Full Comment Definition

The export is considered full when the DOM-loaded comment count equals the network API total available for the loaded note, replies have been expanded, and the top-level/reply counts are recorded in `comments-full.json`. If API merge count is lower than DOM count, keep the DOM export but report the mismatch to the user.
