---
name: xhs-video-links
description: Extract Xiaohongshu user profile video/note links from a provided profile URL. Use when the user asks to input a 小红书/Xiaohongshu user homepage/profile link and output that user's first/latest visible video or note links, especially links that need the logged-in Chrome session, xsec_token, xsec_source=pc_user, or Playwright/CDP extraction.
---

# Xiaohongshu Video Links

## Workflow

Use `scripts/get_xhs_video_links.py` to extract profile links. Prefer CDP mode because Xiaohongshu often requires the user's logged-in Chrome state and site-generated URL parameters.

Run from the `AI博主爬取` project root:

```powershell
python ".agents\skills\xhs-video-links\scripts\get_xhs_video_links.py" "https://www.xiaohongshu.com/user/profile/USER_ID" --count 2
```

The script defaults to:

- connecting to Chrome DevTools on port `9222`
- opening a temporary tab and closing only that tab
- reading visible `/explore/` links from the profile
- clicking each card to verify and capture full `xsec_token` / `xsec_source=pc_user` links

## Preconditions

Ensure a Chrome instance with remote debugging is already running on port `9222`.

Use the existing project/browser startup flow for this workspace before running the script.

If CDP connection fails, check `http://[::1]:9222/json/version`, `http://127.0.0.1:9222/json/version`, and `http://localhost:9222/json/version`. The script automatically tries common loopback endpoints and resolves `webSocketDebuggerUrl`.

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

Use a specific CDP endpoint:

```powershell
python ".agents\skills\xhs-video-links\scripts\get_xhs_video_links.py" "PROFILE_URL" --cdp-url "http://[::1]:9222"
```

## Output Rules

Return the extracted links directly to the user. Mention whether they came from click verification or DOM-only extraction if that affects token completeness.

If the profile has pinned works, the "first two" are the first two visible works in the current profile layout, not necessarily the newest by publish time.

Use English quotes in commands. Warn if the user's command contains Chinese smart quotes like `”`, because PowerShell may parse them incorrectly.
