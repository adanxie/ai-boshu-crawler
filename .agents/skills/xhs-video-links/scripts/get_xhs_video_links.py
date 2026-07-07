from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


DEFAULT_PROXY_URL = os.environ.get("XHS_CDP_PROXY_URL") or os.environ.get("CDP_PROXY_URL") or "http://127.0.0.1:3456"
ROOT = Path(__file__).resolve().parents[4]
CHECK_DEPS_SCRIPT = ROOT / ".agents" / "skills" / "web-access" / "scripts" / "check-deps.mjs"
NOTE_URL_RE = re.compile(r"(?:/explore/|/discovery/item/|/search_result/)([0-9a-fA-F]{16,32})")
URL_OPENER = build_opener(ProxyHandler({}))


def note_id_from_url(url: str) -> str | None:
    match = NOTE_URL_RE.search(str(url or ""))
    return match.group(1) if match else None


def unique_note_links(links: list[str]) -> list[str]:
    seen_note_ids: set[str] = set()
    result: list[str] = []

    for link in links:
        note_id = note_id_from_url(link)
        if not note_id or note_id in seen_note_ids:
            continue
        seen_note_ids.add(note_id)
        result.append(link)

    return result


def proxy_base(value: str | None = None) -> str:
    return str(value or DEFAULT_PROXY_URL).rstrip("/")


def proxy_endpoint(base_url: str, path: str, params: dict[str, str] | None = None) -> str:
    query = urllib.parse.urlencode(params or {})
    return f"{proxy_base(base_url)}{path}" + (f"?{query}" if query else "")


def redact_text(value: object) -> str:
    text = re.sub(
        r"((?:xsec_token|verifyUuid|verify_uuid|web_session|webId)=)[^&\s]+",
        r"\1<redacted>",
        str(value or ""),
        flags=re.IGNORECASE,
    )
    return re.sub(
        r"((?:xsec_token|verifyUuid|verify_uuid|web_session|webId)%3D)[^&\s\"]+",
        r"\1<redacted>",
        text,
        flags=re.IGNORECASE,
    )


def http_json(url: str, payload: object | None = None, *, timeout: int = 60, method: str | None = None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with URL_OPENER.open(request, timeout=timeout) as response:
            text = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(text)
            raise RuntimeError(body.get("error") or redact_text(text)) from exc
        except json.JSONDecodeError:
            raise RuntimeError(redact_text(text) or str(exc)) from exc
    except (OSError, URLError) as exc:
        raise RuntimeError(str(exc)) from exc
    return json.loads(text or "{}")


def http_text_json(url: str, text: str, *, timeout: int = 60):
    request = Request(
        url,
        data=str(text or "").encode("utf-8"),
        headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    try:
        with URL_OPENER.open(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(body)
            raise RuntimeError(payload.get("error") or redact_text(body)) from exc
        except json.JSONDecodeError:
            raise RuntimeError(redact_text(body) or str(exc)) from exc
    except (OSError, URLError) as exc:
        raise RuntimeError(str(exc)) from exc
    return json.loads(body or "{}")


def ensure_proxy_ready(proxy_url: str | None = None) -> None:
    base_url = proxy_base(proxy_url)
    try:
        targets = http_json(proxy_endpoint(base_url, "/targets"), timeout=8)
        if isinstance(targets, list):
            return
    except Exception:
        pass

    if not CHECK_DEPS_SCRIPT.exists():
        raise RuntimeError(f"web-access check-deps script not found: {CHECK_DEPS_SCRIPT}")

    result = subprocess.run(
        ["node", str(CHECK_DEPS_SCRIPT)],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "web-access proxy preflight failed\n"
            f"stdout:\n{result.stdout[-2000:]}\n"
            f"stderr:\n{result.stderr[-2000:]}"
        )

    targets = http_json(proxy_endpoint(base_url, "/targets"), timeout=15)
    if not isinstance(targets, list):
        raise RuntimeError(f"web-access proxy did not return targets: {targets!r}")


def host_for_url(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def chrome_devtools_base(proxy_url: str | None = None) -> str:
    health = http_json(proxy_endpoint(proxy_base(proxy_url), "/health"), timeout=8)
    host = str(health.get("chromeHost") or "127.0.0.1")
    port = int(health.get("chromePort") or 9222)
    return f"http://{host_for_url(host)}:{port}"


def open_visible_chrome_tab(proxy_url: str | None = None, *, timeout: int = 30) -> str:
    base_url = chrome_devtools_base(proxy_url)
    opened = http_json(f"{base_url}/json/new?about:blank", timeout=timeout, method="PUT")
    target_id = str(opened.get("id") or "").strip()
    if not target_id:
        raise RuntimeError(f"Chrome DevTools /json/new did not return a page id: {opened!r}")
    return target_id


def open_tab(url: str, *, proxy_url: str | None = None, timeout: int = 90) -> str:
    ensure_proxy_ready(proxy_url)
    target_id = open_visible_chrome_tab(proxy_url, timeout=timeout)
    if url and url != "about:blank":
        try:
            navigate_tab(target_id, url, proxy_url=proxy_url, timeout=timeout)
        except Exception:
            close_tab(target_id, proxy_url=proxy_url)
            raise
    return target_id


def close_tab(target_id: str, *, proxy_url: str | None = None) -> None:
    if not target_id:
        return
    try:
        http_json(proxy_endpoint(proxy_base(proxy_url), "/close", {"target": target_id}), timeout=20)
    except Exception:
        pass


def navigate_tab(target_id: str, url: str, *, proxy_url: str | None = None, timeout: int = 60) -> None:
    http_json(proxy_endpoint(proxy_base(proxy_url), "/navigate", {"target": target_id, "url": url}), timeout=timeout)


def eval_tab(target_id: str, expression: str, *, proxy_url: str | None = None, timeout: int = 60):
    payload = http_text_json(proxy_endpoint(proxy_base(proxy_url), "/eval", {"target": target_id}), expression, timeout=timeout)
    return payload.get("value")


def click_at(target_id: str, selector: str, *, proxy_url: str | None = None, timeout: int = 30):
    return http_text_json(proxy_endpoint(proxy_base(proxy_url), "/clickAt", {"target": target_id}), selector, timeout=timeout)


def page_info(target_id: str, *, proxy_url: str | None = None, timeout: int = 15) -> dict:
    return http_json(proxy_endpoint(proxy_base(proxy_url), "/info", {"target": target_id}), timeout=timeout)


def wait_for_profile_cards(target_id: str, *, proxy_url: str | None = None, timeout: int = 30) -> None:
    deadline = time.time() + timeout
    last_state = None
    js = """
(() => {
  const text = document.body?.innerText || "";
  return {
    url: location.href,
    title: document.title,
    ready: document.readyState,
    links: document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"],a[href*="/search_result/"]').length,
    riskText: /Security Verification|Request too frequent|安全验证|操作过于频繁|请求过于频繁|请求太频繁/.test(document.title + "\\n" + text),
    excerpt: text.slice(0, 300)
  };
})()
"""
    while time.time() < deadline:
        last_state = eval_tab(target_id, js, proxy_url=proxy_url, timeout=15) or {}
        if int(last_state.get("links") or 0) > 0:
            return
        if last_state.get("riskText"):
            raise RuntimeError(
                "Xiaohongshu profile is blocked by security/rate-limit page: "
                f"{redact_text(last_state.get('title'))} {redact_text(last_state.get('url'))}"
            )
        time.sleep(1)
    raise RuntimeError(
        "Timed out waiting for Xiaohongshu profile note links. "
        f"Last state: {redact_text(json.dumps(last_state, ensure_ascii=False)[:800])}"
    )


def collect_profile_candidates(target_id: str, profile_limit: int, *, proxy_url: str | None = None) -> list[dict]:
    wait_for_profile_cards(target_id, proxy_url=proxy_url, timeout=30)
    time.sleep(1.5)
    js = f"""
(() => {{
  const profileLimit = {int(profile_limit)};
  const noteRe = /(?:\\/explore\\/|\\/discovery\\/item\\/|\\/search_result\\/)([0-9a-fA-F]{{16,32}})/;
  const absolutize = (href) => {{
    try {{ return new URL(href, location.href).toString(); }} catch {{ return ""; }}
  }};
  const rootOf = (anchor) => {{
    let node = anchor;
    for (let i = 0; i < 8 && node; i += 1) {{
      const text = (node.innerText || "").trim();
      const links = node.querySelectorAll?.('a[href*="/explore/"],a[href*="/discovery/item/"],a[href*="/search_result/"]').length || 0;
      if (text.length > 3 && links <= 4) return node;
      node = node.parentElement;
    }}
    return anchor;
  }};
  const imgSrc = (root) => {{
    const img = root?.querySelector?.("img");
    if (!img) return "";
    const srcset = img.getAttribute("srcset") || "";
    return img.currentSrc || img.src || img.getAttribute("data-src") || srcset.split(/[ ,]/)[0] || "";
  }};
  const out = [];
  const seen = new Set();
  for (const anchor of document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"],a[href*="/search_result/"]')) {{
    const href = anchor.href || anchor.getAttribute("href") || "";
    const match = href.match(noteRe);
    if (!match || seen.has(match[1])) continue;
    seen.add(match[1]);
    const root = rootOf(anchor);
    const rawText = (root?.innerText || anchor.innerText || anchor.getAttribute("aria-label") || "").trim();
    const html = root?.innerHTML || "";
    const rect = anchor.getBoundingClientRect();
    out.push({{
      note_id: match[1],
      note_url: absolutize(href),
      title: anchor.getAttribute("title") || anchor.getAttribute("aria-label") || rawText.split("\\n").find(Boolean) || "",
      raw_text: rawText,
      cover_url: imgSrc(root || anchor),
      video_marker: /视频|播放|play|video/i.test(rawText + " " + html),
      is_pinned: /(^|\\n|\\s)(置顶|Pinned)(\\n|\\s|$)/i.test(rawText),
      top: Math.round(rect.top + window.scrollY),
      left: Math.round(rect.left + window.scrollX),
    }});
  }}
  return out.sort((a, b) => a.top - b.top || a.left - b.left).slice(0, profileLimit);
}})()
"""
    payload = eval_tab(target_id, js, proxy_url=proxy_url, timeout=30) or []
    return [item for item in payload if isinstance(item, dict) and item.get("note_id")]


def note_selector(note_id: str) -> str:
    return (
        f'a[href*="/explore/{note_id}"],'
        f'a[href*="/discovery/item/{note_id}"],'
        f'a[href*="/search_result/{note_id}"]'
    )


def wait_for_url_containing(target_id: str, note_id: str, *, proxy_url: str | None = None, timeout: int = 15) -> str:
    deadline = time.time() + timeout
    last_url = ""
    while time.time() < deadline:
        try:
            info = page_info(target_id, proxy_url=proxy_url, timeout=10)
            last_url = str(info.get("url") or "")
            if note_id in last_url:
                return last_url
        except Exception:
            pass
        time.sleep(0.5)
    return last_url


def verify_links_by_click(
    target_id: str,
    links: list[str],
    *,
    profile_url: str,
    proxy_url: str | None = None,
) -> list[str]:
    verified_links: list[str] = []
    for original_link in links:
        note_id = note_id_from_url(original_link)
        if not note_id:
            continue
        try:
            click_at(target_id, note_selector(note_id), proxy_url=proxy_url, timeout=30)
            current_url = wait_for_url_containing(target_id, note_id, proxy_url=proxy_url, timeout=15)
            verified_links.append(current_url if note_id in current_url else original_link)
        except Exception:
            verified_links.append(original_link)
        finally:
            try:
                navigate_tab(target_id, profile_url, proxy_url=proxy_url, timeout=60)
                wait_for_profile_cards(target_id, proxy_url=proxy_url, timeout=20)
            except Exception:
                pass
    return unique_note_links(verified_links)


def extract_profile_links(
    profile_url: str,
    *,
    count: int,
    verify_click: bool = True,
    proxy_url: str | None = None,
) -> list[str]:
    target_id = open_tab(profile_url, proxy_url=proxy_url)
    try:
        candidates = collect_profile_candidates(target_id, count, proxy_url=proxy_url)
        links = unique_note_links([str(item.get("note_url") or "") for item in candidates])[:count]
        if verify_click:
            links = verify_links_by_click(target_id, links, profile_url=profile_url, proxy_url=proxy_url)
        return links[:count]
    finally:
        close_tab(target_id, proxy_url=proxy_url)


def parse_args():
    parser = argparse.ArgumentParser(description="Extract Xiaohongshu profile video/note links.")
    parser.add_argument("profile_url", help="Xiaohongshu user profile URL")
    parser.add_argument("--count", type=int, default=2, help="Number of links to extract")
    parser.add_argument("--proxy-url", default=DEFAULT_PROXY_URL, help="web-access CDP proxy URL. Default: http://127.0.0.1:3456")
    parser.add_argument("--cdp-url", default=None, help="Deprecated compatibility option; use --proxy-url.")
    parser.add_argument("--no-verify-click", action="store_true", help="Do not click cards to capture tokenized URLs")
    return parser.parse_args()


def main():
    args = parse_args()
    if args.cdp_url:
        print("[warn] --cdp-url is ignored; xhs-video-links now uses the web-access CDP proxy.", file=sys.stderr)
    links = extract_profile_links(
        args.profile_url,
        count=args.count,
        verify_click=not args.no_verify_click,
        proxy_url=args.proxy_url,
    )
    for index, link in enumerate(links, start=1):
        print(f"{index}. {link}")


if __name__ == "__main__":
    main()
