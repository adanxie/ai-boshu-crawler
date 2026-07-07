---
name: xhs-video-links
description: Extract Xiaohongshu user profile video/note links from a provided profile URL. Use when the user asks to input a 小红书/Xiaohongshu user homepage/profile link and output that user's first/latest visible video or note links, especially links that need the logged-in Chrome session, xsec_token, xsec_source=pc_user, or native CDP/web-access extraction.
---

# Xiaohongshu Video Links

## Workflow

Use `scripts/get_xhs_video_links.py` to extract profile links. Prefer the native CDP/web-access mode because Xiaohongshu often requires the user's logged-in Chrome state and site-generated URL parameters.

The active path creates a normal visible Chrome tab through Chrome DevTools HTTP `/json/new?about:blank`, then operates only that target through the web-access proxy. Do not replace this with Playwright `connect_over_cdp` over the whole browser, and do not use the web-access proxy's background `/new` route for Xiaohongshu profile extraction.

Run from the `AI博主爬取` project root:

```powershell
python ".agents\skills\xhs-video-links\scripts\get_xhs_video_links.py" "https://www.xiaohongshu.com/user/profile/USER_ID" --count 2
```

The script defaults to:

- checking the project-local web-access proxy and Chrome DevTools on port `9222`
- opening a normal visible temporary tab and closing only that tab
- reading visible `/explore/` links from the profile
- clicking each card to verify and capture full `xsec_token` / `xsec_source=pc_user` links

## Preconditions

Ensure a Chrome instance with remote debugging is already running on port `9222`, and the project-local web-access proxy is healthy.

Use the existing project/browser startup flow for this workspace before running the script.

If CDP/proxy connection fails, run `node .\.agents\skills\web-access\scripts\check-deps.mjs` from the project root. The script uses the proxy health response to find the active Chrome host and port.

## Usage Patterns

Get the first two visible profile works:

```powershell
python ".agents\skills\xhs-video-links\scripts\get_xhs_video_links.py" "PROFILE_URL"
```

Get more links:

```powershell
python ".agents\skills\xhs-video-links\scripts\get_xhs_video_links.py" "PROFILE_URL" --count 5
```

Read DOM-only canonical links without clicking:

```powershell
python ".agents\skills\xhs-video-links\scripts\get_xhs_video_links.py" "PROFILE_URL" --no-verify-click
```

Use a specific web-access proxy endpoint:

```powershell
python ".agents\skills\xhs-video-links\scripts\get_xhs_video_links.py" "PROFILE_URL" --proxy-url "http://127.0.0.1:3456"
```

## Output Rules

Return the extracted links directly to the user. Mention whether they came from click verification or DOM-only extraction if that affects token completeness.

If the profile has pinned works, the "first two" are the first two visible works in the current profile layout, not necessarily the newest by publish time.

Use English quotes in commands. Warn if the user's command contains Chinese smart quotes like `”`, because PowerShell may parse them incorrectly.
