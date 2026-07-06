---
name: douyin-chrome-browser-manifest
description: Use this in the AI blogger crawler project when Douyin daily creator updates should use the Codex Chrome plugin instead of the local web-access CDP proxy to collect creator-page cards, selected latest video metadata, and real media/CDN URLs, then write a JSON file for download_douyin_latest.py --external-browser-manifest.
---

# Douyin Chrome Browser Manifest

Use this skill to produce `downloads/manifests/*-douyin-chrome-browser-results.json`.
The output is consumed by:

```powershell
python .\download_douyin_latest.py --from-feishu --videos-per-creator 1 --external-browser-manifest <json> --transcribe --model large-v3-turbo --device cuda
```

## Rules

- Use the Chrome plugin `chrome:control-chrome`; do not use the old `web-access` CDP proxy for this browser-parsing step.
- Use `node_repl` only for Chrome plugin control. Import the helper from this skill with an absolute `file:///...` URL.
- Do not print, export, or persist cookies, signed request headers, `xsec_token`, or other session secrets.
- Persist only the external manifest JSON: creator identifiers, selected video URLs, public page metadata, cover URL, and media/CDN URLs needed by the downloader.
- Treat the manifest as a local, short-lived download input because cover/media URLs may contain temporary signature query parameters. Do not commit it or paste those URLs into the chat.
- If Douyin shows login, CAPTCHA, security verification, or request-frequency blocks, stop and report it as a browser-state/platform failure.
- Always call `browser.tabs.finalize({ keep: [] })` after Chrome plugin work unless the user explicitly asks to keep a tab open.

## Workflow

1. Read `references/output-contract.md`.
2. Load creators from the project using the same source as the downloader, normally Feishu tracked rows.
3. Initialize the Chrome plugin runtime and name the session.
4. Import `scripts/douyin_chrome_manifest_helpers.mjs`.
5. Call `collectDouyinExternalManifest({ tab, creators, limit, outputPath })`.
6. Verify the JSON has `parsed[].selected[].stream_info.video_url` for every selected video that should be downloaded.
7. Pass the manifest to `download_douyin_latest.py --external-browser-manifest`.

## Minimal REPL Shape

Use an absolute helper path and project output path:

```js
var { collectDouyinExternalManifest } = await import("file:///E:/projects/codexProjects/AI%E5%8D%9A%E4%B8%BB%E7%88%AC%E5%8F%96/.agents/skills/douyin-chrome-browser-manifest/scripts/douyin_chrome_manifest_helpers.mjs");
await browser.nameSession("Douyin Chrome manifest");
var tab = await browser.tabs.new();
var result = await collectDouyinExternalManifest({
  tab,
  creators,
  limit: 1,
  outputPath: "<project-root>/downloads/manifests/<timestamp>-douyin-chrome-browser-results.json"
});
await browser.tabs.finalize({ keep: [] });
nodeRepl.write(JSON.stringify({ outputPath: result.outputPath, summary: result.summary }, null, 2));
```

See `references/output-contract.md` for the creator list shape and validation checklist.
