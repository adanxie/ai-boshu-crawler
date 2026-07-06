import argparse
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
DEFAULT_CDP_PROXY_URL = os.environ.get("FAVORITES_CDP_PROXY_URL", "http://127.0.0.1:3456").rstrip("/")

PLATFORM_LABELS = {
    "bilibili": "B站",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
}


def now_str():
    return datetime.now().isoformat(timespec="seconds")


def ts_slug():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def http_json(url, payload=None, timeout=60):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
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
    request = urllib.request.Request(
        url,
        data=str(text or "").encode("utf-8"),
        headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(body)
            raise RuntimeError(payload.get("error") or body) from exc
        except json.JSONDecodeError:
            raise RuntimeError(body or str(exc)) from exc
    parsed = json.loads(body or "{}")
    if parsed.get("ok") is False:
        raise RuntimeError(parsed.get("error") or body)
    return parsed


def proxy_url(base, path, params=None):
    query = urllib.parse.urlencode(params or {})
    return f"{base}{path}" + (f"?{query}" if query else "")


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


def ensure_proxy(base):
    health = http_json(f"{base}/health", timeout=5)
    if not ((health.get("status") == "ok" or health.get("ok") is True) and health.get("connected") is True):
        raise RuntimeError(
            "shared web-access CDP proxy is running but not connected to Chrome "
            f"(connected={health.get('connected')!r}, chromePort={health.get('chromePort')!r})"
        )
    return health


def cdp_eval(base, target_id, code, timeout=60):
    payload = http_text_json(
        proxy_url(base, "/eval", {"target": target_id}),
        page_expression(code),
        timeout=timeout,
    )
    return payload.get("value")


def run_browser_extraction(url, js_code, *, wait_ms, scroll_rounds, scroll_wait_ms, cdp_proxy_url, timeout=90):
    ensure_proxy(cdp_proxy_url)
    opened = http_json(proxy_url(cdp_proxy_url, "/new", {"url": url}), timeout=timeout)
    target_id = opened["targetId"]
    try:
        time.sleep(max(0, wait_ms) / 1000)
        for _ in range(max(0, scroll_rounds)):
            cdp_eval(
                cdp_proxy_url,
                target_id,
                "() => { window.scrollBy(0, Math.max(700, Math.floor(window.innerHeight * 0.85))); return window.scrollY; }",
                timeout=30,
            )
            time.sleep(max(0, scroll_wait_ms) / 1000)
        return cdp_eval(cdp_proxy_url, target_id, js_code, timeout=timeout)
    finally:
        try:
            http_json(proxy_url(cdp_proxy_url, "/close", {"target": target_id}), timeout=10)
        except Exception:
            pass


def clean_text(value, max_len=240):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_len]


def first_url(value):
    match = re.search(r"https?://[^\s)\]]+", str(value or ""))
    return match.group(0) if match else str(value or "").strip()


def strip_tracking_params(url, *, keep_xhs_sensitive=False):
    url = first_url(url)
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    keep = []
    for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        lower = key.lower()
        if lower in {"spm_id_from", "vd_source", "from", "refer", "share_source", "share_from_user_hidden"}:
            continue
        if "token" in lower and not keep_xhs_sensitive:
            continue
        if lower in {"xsec_token"} and not keep_xhs_sensitive:
            continue
        keep.append((key, value))
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(keep), "")
    )


def extract_bvid(value):
    match = re.search(r"(BV[0-9A-Za-z]{10})", str(value or ""))
    return match.group(1) if match else ""


def extract_aweme_id(value):
    match = re.search(r"/video/(\d+)", str(value or ""))
    return match.group(1) if match else ""


def extract_xhs_note_id(value):
    match = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{20,32})", str(value or ""))
    return match.group(1) if match else ""


def normalize_item(platform, raw, rank, source, *, keep_sensitive_url_params=False):
    item_url = raw.get("item_url") or raw.get("url") or raw.get("video_url") or raw.get("note_url") or ""
    if platform == "bilibili":
        platform_item_id = raw.get("platform_item_id") or raw.get("bvid") or extract_bvid(item_url)
        item_url = f"https://www.bilibili.com/video/{platform_item_id}/" if platform_item_id else item_url
        item_type = "video"
    elif platform == "douyin":
        platform_item_id = raw.get("platform_item_id") or raw.get("aweme_id") or extract_aweme_id(item_url)
        item_url = f"https://www.douyin.com/video/{platform_item_id}" if platform_item_id else item_url
        item_type = "video"
    elif platform == "xiaohongshu":
        platform_item_id = raw.get("platform_item_id") or raw.get("note_id") or extract_xhs_note_id(item_url)
        item_type = raw.get("item_type") or "note"
    else:
        raise RuntimeError(f"unsupported platform: {platform}")
    if not platform_item_id:
        return None
    return {
        "source": "favorite",
        "platform": platform,
        "platform_label": PLATFORM_LABELS[platform],
        "source_record_id": source.get("record_id") or "",
        "source_name": source.get("name") or "",
        "source_url": strip_tracking_params(source.get("url") or ""),
        "favorite_url": strip_tracking_params(source.get("url") or ""),
        "platform_item_id": str(platform_item_id),
        "item_url": strip_tracking_params(item_url, keep_xhs_sensitive=keep_sensitive_url_params),
        "item_type": item_type,
        "title": clean_text(raw.get("title")),
        "author_name": clean_text(raw.get("author_name")),
        "author_url": strip_tracking_params(raw.get("author_url") or ""),
        "rank": rank,
        "raw_text": clean_text(raw.get("raw_text"), max_len=800),
        "extractor_source": raw.get("source") or f"{platform}_favorite_dom",
    }


BILIBILI_JS = r"""() => {
  const abs = (href) => { try { return new URL(href, location.href).href; } catch { return ''; } };
  const text = (node) => (node?.innerText || node?.textContent || '').trim();
  const cardRoot = (a) => {
    let node = a;
    for (let i = 0; i < 8 && node; i++) {
      const t = text(node);
      if (t.length > 10 && t.length < 2500 && node.querySelectorAll?.('a[href*="/video/BV"]').length <= 6) return node;
      node = node.parentElement;
    }
    return a;
  };
  const items = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/video/BV"]')) {
    const href = abs(a.getAttribute('href') || a.href || '');
    const match = href.match(/\/video\/(BV[0-9A-Za-z]{10})/);
    if (!match || seen.has(match[1])) continue;
    seen.add(match[1]);
    const root = cardRoot(a);
    const cardText = text(root);
    const titleNode = root?.querySelector?.('[title]');
    const author = root?.querySelector?.('a[href*="space.bilibili.com"]');
    const title = a.getAttribute('title') || titleNode?.getAttribute('title') || text(a).split('\n').find(Boolean) || '';
    items.push({
      platform_item_id: match[1],
      item_url: `https://www.bilibili.com/video/${match[1]}/`,
      item_type: 'video',
      title,
      author_name: text(author),
      author_url: abs(author?.getAttribute?.('href') || ''),
      raw_text: cardText,
      source: 'bilibili_favorite_dom'
    });
  }
  return { page_url: location.href, page_title: document.title, items };
}"""


DOUYIN_JS = r"""() => {
  const abs = (href) => { try { return new URL(href, location.href).href.split('#')[0]; } catch { return ''; } };
  const text = (node) => (node?.innerText || node?.textContent || '').trim();
  const cardRoot = (a) => {
    let node = a;
    for (let i = 0; i < 8 && node; i++) {
      const t = text(node);
      if (t.length > 5 && t.length < 2500 && node.querySelectorAll?.('a[href*="/video/"]').length <= 6) return node;
      node = node.parentElement;
    }
    return a;
  };
  const items = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/video/"]')) {
    const href = abs(a.getAttribute('href') || a.href || '');
    const match = href.match(/\/video\/(\d+)/);
    if (!match || seen.has(match[1])) continue;
    seen.add(match[1]);
    const root = cardRoot(a);
    const author = root?.querySelector?.('a[href*="/user/"]');
    const raw = text(root);
    const title = a.getAttribute('title') || a.getAttribute('aria-label') || raw.split('\n').find(Boolean) || document.title || '';
    items.push({
      platform_item_id: match[1],
      item_url: `https://www.douyin.com/video/${match[1]}`,
      item_type: 'video',
      title,
      author_name: text(author),
      author_url: abs(author?.getAttribute?.('href') || ''),
      raw_text: raw,
      source: 'douyin_favorite_dom'
    });
  }
  return { page_url: location.href, page_title: document.title, items };
}"""


XIAOHONGSHU_JS = r"""() => {
  const abs = (href) => { try { return new URL(href, location.href).href.split('#')[0]; } catch { return ''; } };
  const text = (node) => (node?.innerText || node?.textContent || '').trim();
  const cardRoot = (a) => {
    let node = a;
    for (let i = 0; i < 8 && node; i++) {
      const t = text(node);
      if (t.length > 4 && t.length < 2500 && node.querySelectorAll?.('a[href*="/explore/"],a[href*="/discovery/item/"]').length <= 6) return node;
      node = node.parentElement;
    }
    return a;
  };
  const items = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]')) {
    const href = abs(a.getAttribute('href') || a.href || '');
    const match = href.match(/\/(?:explore|discovery\/item)\/([0-9a-fA-F]{20,32})/);
    if (!match || seen.has(match[1])) continue;
    seen.add(match[1]);
    const root = cardRoot(a);
    const raw = text(root);
    const author = root?.querySelector?.('a[href*="/user/profile/"]');
    const title = a.getAttribute('title') || a.getAttribute('aria-label') || raw.split('\n').find(Boolean) || '';
    items.push({
      platform_item_id: match[1],
      item_url: href,
      item_type: /视频|video/i.test(raw) ? 'video' : 'note',
      title,
      author_name: text(author),
      author_url: abs(author?.getAttribute?.('href') || ''),
      raw_text: raw,
      source: 'xiaohongshu_favorite_dom'
    });
  }
  return { page_url: location.href, page_title: document.title, items };
}"""


PLATFORM_JS = {
    "bilibili": BILIBILI_JS,
    "douyin": DOUYIN_JS,
    "xiaohongshu": XIAOHONGSHU_JS,
}


def bilibili_fav_api_js(limit):
    return r"""async () => {
  const params = new URL(location.href).searchParams;
  const fid = params.get('fid') || params.get('media_id');
  if (!fid) return null;
  const api = 'https://api.bilibili.com/x/v3/fav/resource/list?media_id=' + encodeURIComponent(fid) +
    '&pn=1&ps=""" + str(max(1, int(limit or 20))) + r"""&keyword=&order=mtime&type=0&tid=0&platform=web';
  const data = await fetch(api, { credentials: 'include' }).then(r => r.json());
  if (data.code !== 0) return { page_url: location.href, page_title: document.title, api_error: data.message || String(data.code), items: [] };
  const medias = data.data?.medias || [];
  return {
    page_url: location.href,
    page_title: data.data?.info?.title || document.title,
    api: 'bilibili_fav_resource_list',
    items: medias.map(m => ({
      platform_item_id: m.bvid,
      item_url: 'https://www.bilibili.com/video/' + m.bvid + '/',
      item_type: 'video',
      title: m.title || '',
      author_name: m.upper?.name || '',
      author_url: m.upper?.mid ? ('https://space.bilibili.com/' + m.upper.mid) : '',
      raw_text: [m.title, m.intro].filter(Boolean).join('\n'),
      source: 'bilibili_favorite_api'
    })).filter(x => x.platform_item_id)
  };
}"""


XIAOHONGSHU_FAVORITE_JS = r"""async () => {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const textOf = (node) => (node?.innerText || node?.textContent || '').trim();
  const abs = (href) => { try { return new URL(href, location.href).href.split('#')[0]; } catch { return ''; } };
  const tabs = [...document.querySelectorAll('.reds-tab-item, div, span, button')];
  const tab = tabs.find(n => textOf(n) === '收藏');
  if (tab && !/active/.test(String(tab.className || ''))) {
    tab.click();
    await sleep(3500);
  }
  const bodyText = document.body?.innerText || '';
  if (/你还没有收藏任何内容/.test(bodyText)) {
    return { page_url: location.href, page_title: document.title, favorite_empty: true, items: [] };
  }
  const cardRoot = (a) => {
    let node = a;
    for (let i = 0; i < 8 && node; i++) {
      const t = textOf(node);
      if (t.length > 4 && t.length < 2500 && node.querySelectorAll?.('a[href*="/explore/"],a[href*="/discovery/item/"]').length <= 6) return node;
      node = node.parentElement;
    }
    return a;
  };
  const items = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]')) {
    const rect = a.getBoundingClientRect();
    const style = getComputedStyle(a);
    if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') continue;
    const href = abs(a.getAttribute('href') || a.href || '');
    const match = href.match(/\/(?:explore|discovery\/item)\/([0-9a-fA-F]{20,32})/);
    if (!match || seen.has(match[1])) continue;
    seen.add(match[1]);
    const root = cardRoot(a);
    const raw = textOf(root);
    const author = root?.querySelector?.('a[href*="/user/profile/"]');
    const title = a.getAttribute('title') || a.getAttribute('aria-label') || raw.split('\n').find(Boolean) || '';
    items.push({
      platform_item_id: match[1],
      item_url: href,
      item_type: /视频|video/i.test(raw) ? 'video' : 'note',
      title,
      author_name: textOf(author),
      author_url: abs(author?.getAttribute?.('href') || ''),
      raw_text: raw,
      source: 'xiaohongshu_favorite_dom'
    });
  }
  return { page_url: location.href, page_title: document.title, items };
}"""


def platform_js(platform, url, limit):
    if platform == "bilibili" and "favlist" in str(url).lower():
        return bilibili_fav_api_js(limit)
    if platform == "xiaohongshu" and "/user/profile/" in str(url).lower():
        return XIAOHONGSHU_FAVORITE_JS
    return PLATFORM_JS[platform]


def extract_links(platform, url, *, limit, source_record_id="", source_name="", cdp_proxy_url=DEFAULT_CDP_PROXY_URL,
                  wait_ms=7000, scroll_rounds=4, scroll_wait_ms=1400, keep_sensitive_url_params=False):
    payload = run_browser_extraction(
        url,
        platform_js(platform, url, limit),
        wait_ms=wait_ms,
        scroll_rounds=scroll_rounds,
        scroll_wait_ms=scroll_wait_ms,
        cdp_proxy_url=cdp_proxy_url,
    )
    if not isinstance(payload, dict):
        raise RuntimeError(f"favorite extractor returned non-object payload: {type(payload).__name__}")
    source = {"record_id": source_record_id, "name": source_name, "url": url}
    items = []
    seen = set()
    for raw in payload.get("items") or []:
        if not isinstance(raw, dict):
            continue
        item = normalize_item(platform, raw, len(items) + 1, source, keep_sensitive_url_params=keep_sensitive_url_params)
        if not item:
            continue
        dedupe_key = (item["platform"], item["platform_item_id"])
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        items.append(item)
        if limit and len(items) >= limit:
            break
    return {
        "kind": "favorite_links",
        "source": "favorite",
        "platform": platform,
        "platform_label": PLATFORM_LABELS[platform],
        "generated_at": now_str(),
        "input_url": strip_tracking_params(url, keep_xhs_sensitive=keep_sensitive_url_params),
        "page_url": strip_tracking_params(payload.get("page_url") or "", keep_xhs_sensitive=keep_sensitive_url_params),
        "page_title": payload.get("page_title") or "",
        "source_record": {
            "record_id": source_record_id,
            "name": source_name,
            "url": strip_tracking_params(url, keep_xhs_sensitive=keep_sensitive_url_params),
        },
        "items": items,
        "summary": {
            "items": len(items),
            "limit": limit,
            "scroll_rounds": scroll_rounds,
            "keep_sensitive_url_params": keep_sensitive_url_params,
        },
    }


def build_parser(platform=None):
    parser = argparse.ArgumentParser(description="Extract favorite item links from a platform page.")
    if platform:
        parser.set_defaults(platform=platform)
    else:
        parser.add_argument("--platform", required=True, choices=sorted(PLATFORM_LABELS))
    parser.add_argument("url", help="Favorite/favorites/profile page URL to inspect in the logged-in browser.")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--source-record-id", default="")
    parser.add_argument("--source-name", default="")
    parser.add_argument("--output", help="Manifest output path. Defaults to downloads/manifests/<ts>-<platform>-favorite-links.json.")
    parser.add_argument("--cdp-proxy-url", default=DEFAULT_CDP_PROXY_URL)
    parser.add_argument("--wait-ms", type=int, default=7000)
    parser.add_argument("--scroll-rounds", type=int, default=4)
    parser.add_argument("--scroll-wait-ms", type=int, default=1400)
    parser.add_argument(
        "--keep-sensitive-url-params",
        action="store_true",
        help="Keep signed query parameters such as xsec_token in the local manifest. Do not commit or paste the output.",
    )
    return parser


def main_for_platform(platform=None):
    parser = build_parser(platform)
    args = parser.parse_args()
    platform_name = args.platform
    manifest = extract_links(
        platform_name,
        args.url,
        limit=args.limit,
        source_record_id=args.source_record_id,
        source_name=args.source_name,
        cdp_proxy_url=args.cdp_proxy_url.rstrip("/"),
        wait_ms=args.wait_ms,
        scroll_rounds=args.scroll_rounds,
        scroll_wait_ms=args.scroll_wait_ms,
        keep_sensitive_url_params=args.keep_sensitive_url_params,
    )
    output = Path(args.output) if args.output else MANIFEST_ROOT / f"{ts_slug()}-{platform_name}-favorite-links.json"
    if not output.is_absolute():
        output = ROOT / output
    manifest["manifest_path"] = str(output)
    write_json(output, manifest)
    print(json.dumps({"manifest": str(output), "summary": manifest["summary"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main_for_platform()
