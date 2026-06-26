"""
Download Douyin video using yt-dlp with fresh video URL from browser.

Workflow:
1. CDP opens Douyin video page
2. Extract video.currentSrc from DOM when it is a direct CDN URL
3. If currentSrc is a browser-only blob URL, fall back to performance resource
   entries and locate the real media-video/media-audio CDN URLs
4. Download with proper Referer/User-Agent headers, merging split streams with
   ffmpeg when needed

This approach bypasses Douyin's anti-bot API detection because:
- We don't call the /aweme/v1/web/aweme/detail/ API
- The CDN URL is pre-signed and extracted from real browser context
- yt-dlp just needs correct headers to download from CDN
"""
import subprocess
import json
import re
import sys
import os
import tempfile
import time
import urllib.parse
from urllib.parse import urlparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BRIDGE_SCRIPT = os.path.join(os.path.dirname(__file__), "douyin_cdp_bridge.mjs")
DEFAULT_PROXY_URL = "http://127.0.0.1:3456"
DEFAULT_BRIDGE_URL = "http://127.0.0.1:3457"
BRIDGE_TABS = {}
NEXT_TAB_ID = 1
CDP_BACKEND = None

# Headers needed for Douyin CDN
REFERER = "https://www.douyin.com/"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
HEADERS = [
    f"Referer:{REFERER}",
    f"User-Agent:{USER_AGENT}",
]
REQUEST_HEADERS = {
    "Referer": REFERER,
    "User-Agent": USER_AGENT,
}


def bridge_url():
    return os.environ.get("DOUYIN_CDP_BRIDGE_URL", DEFAULT_BRIDGE_URL).rstrip("/")


def proxy_url():
    return os.environ.get("DOUYIN_CDP_PROXY_URL", DEFAULT_PROXY_URL).rstrip("/")


def proxy_endpoint(path, params=None):
    query = urllib.parse.urlencode(params or {})
    return f"{proxy_url()}{path}" + (f"?{query}" if query else "")


def direct_cdp_fallback_enabled():
    return str(os.environ.get("DOUYIN_ALLOW_DIRECT_CDP") or "").strip().lower() in {"1", "true", "yes", "on"}


def http_json(url, payload=None, timeout=60):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = Request(url, data=data, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(text)
            raise RuntimeError(body.get("error") or text) from exc
        except json.JSONDecodeError:
            raise RuntimeError(text or str(exc)) from exc
    body = json.loads(text or "{}")
    if body.get("ok") is False:
        raise RuntimeError(body.get("error") or text)
    return body


def http_text_json(url, text, timeout=60):
    request = Request(
        url,
        data=str(text or "").encode("utf-8"),
        headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body_text = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(body_text)
            raise RuntimeError(body.get("error") or body_text) from exc
        except json.JSONDecodeError:
            raise RuntimeError(body_text or str(exc)) from exc
    body = json.loads(body_text or "{}")
    if body.get("ok") is False or body.get("error"):
        raise RuntimeError(body.get("error") or body_text)
    return body


def ensure_cdp_backend():
    global CDP_BACKEND
    if CDP_BACKEND:
        return CDP_BACKEND
    shared_url = proxy_url()
    proxy_error = None
    if shared_url:
        try:
            health = http_json(f"{shared_url}/health", timeout=3)
            if (health.get("status") == "ok" or health.get("ok") is True) and health.get("connected") is True:
                CDP_BACKEND = "proxy"
                return CDP_BACKEND
            proxy_error = RuntimeError(
                "shared proxy is running but not connected to Chrome "
                f"(connected={health.get('connected')!r}, chromePort={health.get('chromePort')!r})"
            )
        except Exception as exc:
            proxy_error = exc
    if direct_cdp_fallback_enabled():
        ensure_bridge()
        CDP_BACKEND = "bridge"
        return CDP_BACKEND
    detail = f" Shared proxy error: {proxy_error}" if proxy_error else ""
    raise RuntimeError(
        f"Shared CDP proxy is not reachable at {shared_url}.{detail} "
        "Refusing to start the direct Douyin CDP bridge by default because a new direct Chrome "
        "debugging client can trigger the Chrome authorization prompt. Start/authorize the shared "
        "web-access proxy once, or set DOUYIN_ALLOW_DIRECT_CDP=1 for an intentional one-off direct fallback."
    )


def ensure_bridge():
    url = bridge_url()
    try:
        return http_json(f"{url}/health", timeout=3)
    except Exception as first_error:
        if not os.path.exists(BRIDGE_SCRIPT):
            raise RuntimeError(f"CDP bridge script not found: {BRIDGE_SCRIPT}") from first_error
        env = os.environ.copy()
        parsed = urlparse(url)
        if parsed.port:
            env["DOUYIN_CDP_BRIDGE_PORT"] = str(parsed.port)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            ["node", BRIDGE_SCRIPT],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=creationflags,
        )
        deadline = time.time() + 90
        last_error = first_error
        while time.time() < deadline:
            try:
                return http_json(f"{url}/health", timeout=5)
            except Exception as exc:
                last_error = exc
                time.sleep(1)
        raise RuntimeError(f"CDP bridge did not become ready at {url}: {last_error}") from last_error


def page_expression(code):
    code = str(code or "").strip()
    if (
        code.startswith("() =>")
        or code.startswith("async () =>")
        or code.startswith("function")
        or code.startswith("async function")
    ):
        return f"({code})()"
    return code


def cdp_run(steps, tab=None, timeout=60):
    """Run the subset of CDP steps used by this skill through the shared proxy or explicit bridge."""
    backend = None
    try:
        backend = ensure_cdp_backend()
    except Exception as exc:
        print(f"  CDP setup failed: {exc}")
        return None
    if backend == "proxy":
        return cdp_run_proxy(steps, tab=tab, timeout=timeout)
    return cdp_run_bridge(steps, tab=tab, timeout=timeout)


def cdp_run_proxy(steps, tab=None, timeout=60):
    """Run CDP-like steps through the shared web-access proxy at 127.0.0.1:3456."""
    global NEXT_TAB_ID
    try:
        current = BRIDGE_TABS.get(tab) if tab else None
        tab_alias = tab
        result_steps = []
        for step in steps:
            if "newTab" in step:
                spec = step["newTab"]
                if isinstance(spec, dict):
                    url = spec.get("url") or "about:blank"
                elif spec is True:
                    url = "about:blank"
                else:
                    url = str(spec)
                opened = http_json(proxy_endpoint("/new", {"url": url}), timeout=timeout)
                tab_alias = f"t{NEXT_TAB_ID}"
                NEXT_TAB_ID += 1
                current = {"targetId": opened["targetId"]}
                BRIDGE_TABS[tab_alias] = current
                result_steps.append({"action": "newTab", "status": "ok", "output": opened})
            elif "goto" in step:
                if not current:
                    raise RuntimeError("goto requires an open tab")
                target = step["goto"].get("url") if isinstance(step["goto"], dict) else step["goto"]
                output = http_json(
                    proxy_endpoint("/navigate", {"target": current["targetId"], "url": str(target)}),
                    timeout=timeout + 15,
                )
                result_steps.append({"action": "goto", "status": "ok", "output": output})
            elif "sleep" in step:
                time.sleep(max(0, float(step["sleep"])) / 1000)
                result_steps.append({"action": "sleep", "status": "ok"})
            elif "pageFunction" in step:
                if not current:
                    raise RuntimeError("pageFunction requires an open tab")
                output = http_text_json(
                    proxy_endpoint("/eval", {"target": current["targetId"]}),
                    page_expression(step["pageFunction"]),
                    timeout=timeout + 15,
                ).get("value")
                result_steps.append({"action": "pageFunction", "status": "ok", "output": output})
            elif "closeTab" in step:
                close_alias = step["closeTab"] if isinstance(step["closeTab"], str) else tab_alias
                target = BRIDGE_TABS.pop(close_alias, None) or current
                if target:
                    http_json(proxy_endpoint("/close", {"target": target["targetId"]}), timeout=timeout)
                result_steps.append({"action": "closeTab", "status": "ok"})
            else:
                raise RuntimeError(f"Unsupported proxy CDP step: {step}")
        return {"status": "ok", "tab": tab_alias, "steps": result_steps}
    except Exception as exc:
        print(f"  CDP proxy failed: {exc}")
        return None


def cdp_run_bridge(steps, tab=None, timeout=60):
    """Run CDP steps through the legacy direct bridge after explicit opt-in."""
    global NEXT_TAB_ID
    try:
        ensure_bridge()
        current = BRIDGE_TABS.get(tab) if tab else None
        tab_alias = tab
        result_steps = []
        for step in steps:
            if "newTab" in step:
                spec = step["newTab"]
                if isinstance(spec, dict):
                    url = spec.get("url") or "about:blank"
                    background = bool(spec.get("background", False))
                elif spec is True:
                    url = "about:blank"
                    background = False
                else:
                    url = str(spec)
                    background = False
                opened = http_json(
                    f"{bridge_url()}/new",
                    {"url": url, "background": background},
                    timeout=timeout,
                )
                tab_alias = f"t{NEXT_TAB_ID}"
                NEXT_TAB_ID += 1
                current = {
                    "targetId": opened["targetId"],
                    "sessionId": opened["sessionId"],
                }
                BRIDGE_TABS[tab_alias] = current
                result_steps.append({"action": "newTab", "status": "ok", "output": opened})
            elif "goto" in step:
                if not current:
                    raise RuntimeError("goto requires an open tab")
                target = step["goto"].get("url") if isinstance(step["goto"], dict) else step["goto"]
                expr = f"(() => {{ const url = {json.dumps(str(target))}; setTimeout(() => {{ window.location.href = url; }}, 0); return url; }})()"
                output = http_json(
                    f"{bridge_url()}/eval",
                    {"sessionId": current["sessionId"], "expression": expr, "timeoutMs": timeout * 1000},
                    timeout=timeout + 15,
                ).get("value")
                result_steps.append({"action": "goto", "status": "ok", "output": output})
            elif "sleep" in step:
                time.sleep(max(0, float(step["sleep"])) / 1000)
                result_steps.append({"action": "sleep", "status": "ok"})
            elif "pageFunction" in step:
                if not current:
                    raise RuntimeError("pageFunction requires an open tab")
                output = http_json(
                    f"{bridge_url()}/eval",
                    {
                        "sessionId": current["sessionId"],
                        "expression": page_expression(step["pageFunction"]),
                        "timeoutMs": timeout * 1000,
                    },
                    timeout=timeout + 15,
                ).get("value")
                result_steps.append({"action": "pageFunction", "status": "ok", "output": output})
            elif "closeTab" in step:
                close_alias = step["closeTab"] if isinstance(step["closeTab"], str) else tab_alias
                target = BRIDGE_TABS.pop(close_alias, None) or current
                if target:
                    http_json(f"{bridge_url()}/close", {"targetId": target["targetId"]}, timeout=timeout)
                result_steps.append({"action": "closeTab", "status": "ok"})
            else:
                raise RuntimeError(f"Unsupported bridge CDP step: {step}")
        return {"status": "ok", "tab": tab_alias, "steps": result_steps}
    except Exception as exc:
        print(f"  CDP bridge failed: {exc}")
        return None


def unwrap_cdp_value(value):
    """Convert cdp-skill's typed JSON value into normal Python values."""
    if not isinstance(value, dict) or "type" not in value:
        return value

    value_type = value.get("type")
    if value_type in ("string", "number", "boolean"):
        return value.get("value")
    if value_type in ("null", "undefined"):
        return None
    if value_type == "array":
        return [unwrap_cdp_value(item) for item in value.get("items", [])]
    if value_type == "object":
        return {
            key: unwrap_cdp_value(item)
            for key, item in value.get("entries", {}).items()
        }
    return value.get("value")


def get_page_function_value(data):
    if not data or data.get("status") != "ok":
        return None
    for step in data.get("steps", []):
        if step.get("action") == "pageFunction":
            return unwrap_cdp_value(step.get("output"))
    return None


def normalize_url(url):
    """Ensure URL is the full video page URL, not a short link."""
    if 'v.douyin.com' in url:
        # Short link - need to navigate to it to get redirected
        return None  # Will navigate directly
    return url


def get_media_urls_from_performance(tab):
    """Find real Douyin media URLs when the page plays via browser-only blob."""
    # Nudge playback so MSE resources are requested and show up in performance.
    cdp_run([{
        "pageFunction": """() => {
            const video = document.querySelector('video');
            if (!video) return false;
            video.muted = true;
            const playPromise = video.play?.();
            if (playPromise?.catch) playPromise.catch(() => {});
            return true;
        }"""
    }, {"sleep": 3000}], tab=tab)

    js_code = """() => {
        const mediaRe = /media-(video|audio)|mime_type=video_mp4|v\\d+-web\\.douyinvod\\.com/i;
        const urls = [...new Set(
            performance.getEntriesByType('resource')
                .map(entry => entry.name)
                .filter(url => mediaRe.test(url))
        )];
        return urls.map(url => {
            let br = 0;
            try {
                const parsed = new URL(url);
                br = Number(parsed.searchParams.get('br') || parsed.searchParams.get('bt') || 0);
            } catch {}
            const lower = url.toLowerCase();
            const kind = lower.includes('media-audio')
                ? 'audio'
                : lower.includes('media-video')
                    ? 'video'
                    : 'unknown';
            return {url, kind, br};
        });
    }"""
    data = cdp_run([{"pageFunction": js_code}], tab=tab)
    media = get_page_function_value(data) or []
    media = [item for item in media if isinstance(item, dict) and item.get("url")]

    videos = [item for item in media if item.get("kind") == "video"]
    audios = [item for item in media if item.get("kind") == "audio"]

    best_video = max(videos, key=lambda item: item.get("br") or 0, default=None)
    best_audio = max(audios, key=lambda item: item.get("br") or 0, default=None)
    return best_video, best_audio, media


def get_video_url_and_title(url):
    """Open Douyin video page via CDP and extract video URL from DOM."""
    # Step 1: Open douyin homepage first
    print("  [1/4] Opening Douyin...")
    data = cdp_run([{"newTab": "https://www.douyin.com"}, {"sleep": 3000}])
    if not data or data.get("status") != "ok":
        print("  Failed: could not open Douyin")
        return None, None, None, None

    tab = data.get("tab", "t1")
    print(f"  [2/4] Navigating to video (tab: {tab})...")

    # Step 2: Navigate to video URL
    data = cdp_run([{"goto": url}, {"sleep": 5000}], tab=tab)
    if not data or data.get("status") != "ok":
        print("  Navigation failed")
        return None, None, None, tab

    # Step 3: Get page title
    data = cdp_run([{"pageFunction": "() => document.title"}], tab=tab)
    title = get_page_function_value(data) or "video"
    print(f"  [3/4] Title: {title}")

    # Step 4: Extract video URL from DOM
    print("  [4/4] Extracting video URL from DOM...")
    js_code = """() => {
        const v = document.querySelector('video');
        if (!v) return null;
        return v.currentSrc || v.src;
    }"""
    data = cdp_run([{"pageFunction": js_code}], tab=tab)
    if not data or data.get("status") != "ok":
        print("  Failed to extract video URL")
        return None, None, title, tab

    video_url = get_page_function_value(data)

    if video_url and not video_url.startswith("blob:"):
        return video_url, None, title, tab

    if video_url and video_url.startswith("blob:"):
        print("  Found browser-only blob URL; falling back to performance media entries...")
    else:
        print("  video.currentSrc is empty; falling back to performance media entries...")

    best_video, best_audio, media = get_media_urls_from_performance(tab)
    if not best_video:
        print(f"  Failed: found {len(media)} media-like resources, but no media-video URL")
        return None, None, title, tab

    print(f"  Fallback video stream: {best_video['url'][:80]}...")
    if best_audio:
        print(f"  Fallback audio stream: {best_audio['url'][:80]}...")
    else:
        print("  Warning: no separate audio stream found")

    return best_video["url"], (best_audio or {}).get("url"), title, tab


def download_with_ytdlp(video_url, output_template=None, extra_args=None):
    """Download video using yt-dlp with proper headers."""
    output = output_template or "%(title)s.%(ext)s"

    cmd = [
        "yt-dlp",
        "--add-headers", f"Referer:{REFERER}",
        "--add-headers", f"User-Agent:{USER_AGENT}",
        "-o", output
    ]

    if extra_args:
        cmd.extend(extra_args)

    cmd.append(video_url)

    print(f"\n  Running: yt-dlp {video_url[:80]}...")
    result = subprocess.run(cmd, capture_output=True, timeout=300)

    if result.returncode != 0:
        print(f"  yt-dlp failed:")
        print(result.stderr.decode("utf-8", errors="replace")[-1500:])
        return False

    # Show last few lines of output
    output_text = result.stdout.decode("utf-8", errors="replace")
    print(output_text[-800:] if len(output_text) > 800 else output_text)
    return True


def has_arg(args, *names):
    args = args or []
    return any(arg == name or any(arg.startswith(f"{name}=") for name in names)
               for arg in args for name in names)


def is_audio_only_request(extra_args):
    return has_arg(extra_args, "-x", "--extract-audio", "--audio-format")


def sanitize_filename(value):
    value = re.sub(r'[<>:"/\\\\|?*]+', "_", value or "video")
    value = re.sub(r"\s+", " ", value).strip(" .")
    return value[:120] or "video"


def resolve_output_path(output_template, title, ext="mp4"):
    safe_title = sanitize_filename(title)
    output = output_template or "%(title)s.%(ext)s"
    output = output.replace("%(title)s", safe_title)
    output = output.replace("%(ext)s", ext)
    output = re.sub(r"%\([^)]+\)s", safe_title, output)
    return os.path.abspath(output)


def download_direct(url, output_path, label):
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    print(f"  Downloading {label}: {url[:80]}...")
    request = Request(url, headers=REQUEST_HEADERS)
    try:
        with urlopen(request, timeout=60) as response, open(output_path, "wb") as f:
            total = response.headers.get("Content-Length")
            downloaded = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
            size_info = f"{downloaded / 1024 / 1024:.1f} MiB"
            if total:
                size_info += f" / {int(total) / 1024 / 1024:.1f} MiB"
            print(f"  Downloaded {label}: {size_info}")
        return True
    except Exception as exc:
        print(f"  Failed to download {label}: {exc}")
        return False


def merge_streams(video_path, audio_path, output_path):
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-i", video_path,
        "-i", audio_path,
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c", "copy",
        "-shortest",
        output_path,
    ]
    print(f"  Merging streams with ffmpeg -> {output_path}")
    result = subprocess.run(cmd, capture_output=True, timeout=300)
    if result.returncode != 0:
        print("  ffmpeg merge failed:")
        print(result.stderr.decode("utf-8", errors="replace")[-1500:])
        return False
    print("  Merge complete")
    return True


def download_split_streams(video_url, audio_url, output_template, title, extra_args=None):
    """Fallback for MSE/blob playback where video/audio are separate resources."""
    if has_arg(extra_args, "--skip-download"):
        print("\n  --skip-download requested; selected fallback media streams only:")
        print(f"  video: {video_url}")
        if audio_url:
            print(f"  audio: {audio_url}")
        return True

    if is_audio_only_request(extra_args):
        if not audio_url:
            print("  Audio-only request failed: no audio stream found")
            return False
        print("\n  Audio-only request detected; downloading fallback audio stream with yt-dlp...")
        return download_with_ytdlp(audio_url, output_template, extra_args)

    if extra_args:
        print("  Note: split-stream fallback ignores yt-dlp format flags and merges best detected video/audio streams.")

    final_path = resolve_output_path(output_template, title, "mp4")
    with tempfile.TemporaryDirectory(prefix="douyin_streams_") as tmpdir:
        video_path = os.path.join(tmpdir, "video.mp4")
        audio_path = os.path.join(tmpdir, "audio.m4a")

        if not download_direct(video_url, video_path, "video stream"):
            return False
        if not audio_url:
            print("  No audio stream found; saving video-only file")
            os.makedirs(os.path.dirname(final_path) or ".", exist_ok=True)
            os.replace(video_path, final_path)
            return True
        if not download_direct(audio_url, audio_path, "audio stream"):
            return False
        return merge_streams(video_path, audio_path, final_path)


def close_cdp_tab(tab):
    if tab:
        cdp_run([{"closeTab": tab}], tab=tab, timeout=10)


def main():
    if len(sys.argv) < 2:
        print("Usage: python dy_yt.py <douyin_url> [output_template] [yt-dlp args...]")
        print("Examples:")
        print("  python dy_yt.py https://v.douyin.com/Bcc5DDOY2cs/")
        print("  python dy_yt.py https://v.douyin.com/Bcc5DDOY2cs/ '%(title)s.%(ext)s'")
        print("  python dy_yt.py https://v.douyin.com/Bcc5DDOY2cs/ 'audio.%(ext)s' -x --audio-format mp3")
        sys.exit(1)

    url = sys.argv[1]
    output = sys.argv[2] if len(sys.argv) > 2 else "%(title)s.%(ext)s"
    extra_args = sys.argv[3:] if len(sys.argv) > 3 else None

    # Clean output path
    output = output.strip()

    print(f"\n=== Douyin Download with yt-dlp ===")
    print(f"URL: {url}")
    print(f"Output: {output}")

    tab = None
    try:
        # Step 1: Get fresh video URL from browser
        video_url, audio_url, title, tab = get_video_url_and_title(url)
        if not video_url:
            print("\nFailed: Could not extract video URL from page")
            print("  The video may not have loaded, or the page structure changed")
            sys.exit(1)

        print(f"\n  Video URL: {video_url[:80]}...")

        # Step 2: Download with yt-dlp or split-stream fallback
        print(f"\nDownloading...")
        if audio_url:
            success = download_split_streams(video_url, audio_url, output, title, extra_args)
        else:
            success = download_with_ytdlp(video_url, output, extra_args)

        if success:
            print("\n=== Download complete! ===")
        else:
            print("\n=== Download failed ===")
            sys.exit(1)
    finally:
        close_cdp_tab(tab)


if __name__ == "__main__":
    main()
