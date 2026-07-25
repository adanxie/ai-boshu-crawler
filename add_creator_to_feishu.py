import argparse
import html
import json
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import cross_platform_model as cross_model
import download_bili_following_latest as bili
import platform_schema as ps


ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)

FIELD_SET = [
    "博主名称",
    "来源",
    "主页链接",
    "平台用户ID",
    "是否持续跟踪",
    "小红书获赞收藏数显示",
    "小红书获赞收藏数数字",
    "平台",
    "粉丝数显示",
    "粉丝数数字",
    "最近采集时间",
    cross_model.CREATOR_IDENTITY_FIELD,
    cross_model.CREATOR_COLLECTION_STRATEGY_FIELD,
]

REQUIRED_BY_PLATFORM = {
    "bili": ["博主名称", "主页链接", "平台用户ID", "平台", "是否持续跟踪", "最近采集时间"],
    "douyin": ["博主名称", "主页链接", "平台用户ID", "平台", "是否持续跟踪", "最近采集时间"],
    "xiaohongshu": ["博主名称", "主页链接", "平台用户ID", "平台", "是否持续跟踪", "最近采集时间"],
    "youtube": ["博主名称", "主页链接", "平台用户ID", "平台", "是否持续跟踪", "最近采集时间"],
}

CREATOR_FIELD_SPECS = {
    **cross_model.CREATOR_MODEL_FIELDS,
    "平台": ps.PLATFORM_FIELD_SPEC_MULTI,
    "平台用户ID": ps.CREATOR_PLATFORM_ID_FIELD_SPEC,
    "主页链接": {"type": "text", "name": "主页链接", "style": {"type": "url"}},
    "是否持续跟踪": {"type": "checkbox", "name": "是否持续跟踪"},
    "小红书获赞收藏数显示": {"type": "text", "name": "小红书获赞收藏数显示"},
    "小红书获赞收藏数数字": {
        "type": "number",
        "name": "小红书获赞收藏数数字",
        "style": {
            "type": "plain",
            "precision": 0,
            "percentage": False,
            "thousands_separator": True,
        },
    },
}


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def plain_url(value):
    text = html.unescape(str(value or "").strip())
    match = re.search(r"https?://[^\s)\]]+", text)
    if match:
        return match.group(0).rstrip(".,;")
    return text.rstrip(".,;")


def read_urls(args):
    urls = []
    for item in args.url or []:
        url = plain_url(item)
        if url:
            urls.append(url)
    if args.urls_file:
        path = Path(args.urls_file)
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            url = plain_url(line)
            if url:
                urls.append(url)
    seen = set()
    unique = []
    for url in urls:
        key = url.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(url)
    if not unique:
        raise RuntimeError("No creator homepage URLs were provided. Use --url or --urls-file.")
    if len(unique) > args.max_creators:
        raise RuntimeError(f"Refusing to process {len(unique)} URLs; --max-creators is {args.max_creators}.")
    return unique


def request_json(url, *, referer, timeout=20):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": referer,
            "Accept": "application/json, text/plain, */*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body[:500]}") from exc
    return json.loads(text)


def request_text(url, *, referer=None, timeout=20):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": referer or url,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def http_json(url, *, method="GET", data=None, headers=None, timeout=30):
    body = None
    if data is not None:
        body = data.encode("utf-8") if isinstance(data, str) else data
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode("utf-8", errors="replace")
    return json.loads(text) if text else {}


def parse_count_value(text):
    raw = str(text or "").strip().replace(",", "")
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(万|亿|w|W|k|K)?", raw)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2)
    if unit == "亿":
        value *= 100000000
    elif unit in {"万", "w", "W"}:
        value *= 10000
    elif unit in {"k", "K"}:
        value *= 1000
    return int(round(value))


def format_count_cn(value):
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value)
    if number >= 100000000:
        return f"{number / 100000000:.1f}".rstrip("0").rstrip(".") + "亿"
    if number >= 10000:
        return f"{number / 10000:.1f}".rstrip("0").rstrip(".") + "万"
    return str(number)


def detect_platform(url, requested):
    lower = url.lower()
    detected = None
    if re.search(r"space\.bilibili\.com/\d+", lower) or "b23.tv" in lower:
        detected = "bili"
    elif re.search(r"douyin\.com/user/[^/?#\s]+", lower):
        detected = "douyin"
    elif "xiaohongshu.com" in lower or "xhslink.com" in lower:
        detected = "xiaohongshu"
    elif re.search(r"(?:youtube\.com|youtu\.be)/(?:@|channel/|c/|user/)", lower):
        detected = "youtube"
    if requested != "auto":
        if detected and detected != requested:
            raise RuntimeError(f"URL looks like {detected}, but --platform={requested}.")
        return requested
    if not detected:
        raise RuntimeError("Unsupported or unrecognized creator homepage URL.")
    return detected


def extract_bili_mid(url):
    match = re.search(r"space\.bilibili\.com/(\d+)", url, flags=re.I)
    return match.group(1) if match else ""


def clean_bili_name(text):
    name = re.sub(r"\s*的个人空间.*$", "", str(text or "")).strip()
    name = re.sub(r"[_\- ]*哔哩哔哩[_\- ]*bilibili\s*$", "", name, flags=re.I).strip()
    return name


def fetch_bili_profile(url):
    mid = extract_bili_mid(url)
    if not mid:
        raise RuntimeError("Bilibili URL must contain space.bilibili.com/<mid>.")
    homepage = f"https://space.bilibili.com/{mid}"
    profile = {
        "platform": "bili",
        "url": homepage,
        "platform_id": mid,
        "name": "",
        "fans_display": None,
        "fans_number": None,
        "field_sources": {
            "主页链接": "input_url",
            "平台用户ID": "url",
            "平台": "detector",
            "是否持续跟踪": "argument_default",
            "最近采集时间": "local_clock",
        },
    }
    api_url = "https://api.bilibili.com/x/web-interface/card?" + urllib.parse.urlencode({"mid": mid, "photo": "true"})
    try:
        payload = request_json(api_url, referer=homepage)
        if payload.get("code") != 0:
            raise RuntimeError(f"Bilibili card API returned {payload.get('code')}: {payload.get('message')}")
        card = ((payload.get("data") or {}).get("card") or {})
        profile["name"] = str(card.get("name") or "").strip()
        profile["field_sources"]["博主名称"] = "bilibili_card_api"
        fans = card.get("fans")
        if isinstance(fans, int):
            profile["fans_number"] = fans
            profile["fans_display"] = format_count_cn(fans)
            profile["field_sources"]["粉丝数数字"] = "bilibili_card_api"
            profile["field_sources"]["粉丝数显示"] = "bilibili_card_api"
    except Exception as exc:
        profile["api_warning"] = str(exc)

    if not profile["name"]:
        html = request_text(homepage, referer=homepage)
        title_match = re.search(r"<title>(.*?)</title>", html, flags=re.I | re.S)
        profile["name"] = clean_bili_name(title_match.group(1) if title_match else "")
        if profile["name"]:
            profile["field_sources"]["博主名称"] = "bilibili_space_title"
    if not profile["name"]:
        raise RuntimeError("Could not parse Bilibili creator name from API or homepage title.")
    return profile


def fetch_youtube_profile(url):
    homepage = str(url or "").strip().rstrip("/")
    if not re.search(r"(?:youtube\.com|youtu\.be)/(?:@|channel/|c/|user/)", homepage, flags=re.I):
        raise RuntimeError("YouTube URL must be a channel homepage URL.")
    videos_url = homepage if homepage.lower().endswith("/videos") else f"{homepage}/videos"
    result = bili.run_command(
        [
            "yt-dlp",
            "--no-update",
            "--js-runtimes",
            "node",
            "--flat-playlist",
            "--playlist-end",
            "1",
            "--dump-single-json",
            videos_url,
        ],
        timeout=120,
    )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Could not parse YouTube channel metadata: {exc}") from exc
    channel_id = str(payload.get("channel_id") or payload.get("id") or "").strip()
    name = str(payload.get("channel") or payload.get("uploader") or payload.get("title") or "").strip()
    name = re.sub(r"\s*-\s*Videos\s*$", "", name, flags=re.I).strip()
    if not channel_id.startswith("UC"):
        raise RuntimeError("YouTube channel metadata did not expose a stable channel ID.")
    if not name:
        raise RuntimeError("YouTube channel metadata did not expose a channel name.")
    canonical_homepage = f"https://www.youtube.com/channel/{channel_id}"
    followers = payload.get("channel_follower_count")
    return {
        "platform": "youtube",
        "url": canonical_homepage,
        "platform_id": channel_id,
        "name": name,
        "fans_display": format_count_cn(followers) if isinstance(followers, int) else None,
        "fans_number": followers if isinstance(followers, int) else None,
        "field_sources": {
            "博主名称": "youtube_ytdlp_channel",
            "主页链接": "youtube_channel_id",
            "平台用户ID": "youtube_ytdlp_channel",
            "平台": "detector",
            "是否持续跟踪": "argument_default",
            "最近采集时间": "local_clock",
            "粉丝数显示": "youtube_ytdlp_channel" if isinstance(followers, int) else "unavailable",
            "粉丝数数字": "youtube_ytdlp_channel" if isinstance(followers, int) else "unavailable",
        },
        "input_homepage": homepage,
    }


def extract_sec_uid(url):
    match = re.search(r"/user/([^/?#\s)\]]+)", str(url or ""))
    return match.group(1) if match else ""


def extract_xhs_user_id(url):
    match = re.search(r"xiaohongshu\.com/user/profile/([^/?#\s)\]]+)", str(url or ""), flags=re.I)
    return match.group(1) if match else ""


def normalize_xhs_homepage(url):
    user_id = extract_xhs_user_id(url)
    if not user_id:
        raise RuntimeError("Xiaohongshu URL must contain xiaohongshu.com/user/profile/<user_id>.")
    return user_id, f"https://www.xiaohongshu.com/user/profile/{user_id}"


def sanitize_url_for_manifest(url):
    parsed = urllib.parse.urlsplit(str(url or ""))
    if "xiaohongshu.com" not in parsed.netloc.lower():
        return url
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    kept = [(key, value) for key, value in query if key.lower() != "xsec_token"]
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(kept), parsed.fragment)
    )


def clean_douyin_name(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"的抖音(?:主页)?(?:\s*[-_].*)?$", "", text).strip()
    text = re.sub(r"\s*[-_]\s*抖音.*$", "", text).strip()
    text = re.sub(r"的抖音主页.*$", "", text).strip()
    text = re.sub(r" - Douyin.*$", "", text, flags=re.I).strip()
    return text


def parse_douyin_stats(text):
    body = re.sub(r"\s+", " ", str(text or ""))
    patterns = [
        r"粉丝\s*([0-9]+(?:\.[0-9]+)?(?:万|亿|w|W|k|K)?)",
        r"([0-9]+(?:\.[0-9]+)?(?:万|亿|w|W|k|K)?)\s*粉丝",
        r"followers?\s*([0-9]+(?:\.[0-9]+)?(?:万|亿|w|W|k|K)?)",
    ]
    for pattern in patterns:
        match = re.search(pattern, body, flags=re.I)
        if match:
            display = match.group(1)
            return display, parse_count_value(display)
    return None, None


def parse_douyin_name_from_body(text):
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    ignored = {
        "搜索",
        "关注",
        "朋友",
        "我的",
        "直播",
        "投稿",
        "私信",
        "通知",
        "作品",
        "推荐",
        "喜欢",
    }
    for index, line in enumerate(lines):
        if line != "关注" or index < 1:
            continue
        if index + 2 >= len(lines) or lines[index + 2] != "粉丝":
            continue
        candidate = lines[index - 1]
        if candidate in ignored or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:万|亿)?", candidate):
            continue
        return clean_douyin_name(candidate)
    return ""


def fetch_douyin_profile(url):
    sec_uid = extract_sec_uid(url)
    if not sec_uid:
        raise RuntimeError("Douyin URL must contain douyin.com/user/<sec_uid>.")
    homepage = f"https://www.douyin.com/user/{sec_uid}"
    try:
        import download_douyin_latest as douyin
    except Exception as exc:
        raise RuntimeError(f"Cannot import Douyin CDP helpers: {exc}") from exc

    tab = None
    try:
        data = douyin.cdp_run([douyin.new_tab_step(homepage), {"sleep": 9000}], timeout=120)
        tab = data.get("tab")
        douyin.cdp_run(
            [
                {
                    "pageFunction": """() => {
                        window.scrollTo(0, Math.min(document.body.scrollHeight || 0, 900));
                        return true;
                    }"""
                },
                {"sleep": 1500},
            ],
            tab=tab,
            timeout=120,
        )
        js_code = """() => {
            const meta = (name) => document.querySelector(`meta[name="${name}"]`)?.content || '';
            const prop = (name) => document.querySelector(`meta[property="${name}"]`)?.content || '';
            const text = document.body?.innerText || '';
            const jsonText = [...document.querySelectorAll('script')]
                .map(s => s.textContent || '')
                .filter(t => /sec_uid|nickname|follower/i.test(t))
                .slice(0, 5)
                .join('\\n')
                .slice(0, 12000);
            return {
                page_url: location.href,
                title: document.title || '',
                og_title: prop('og:title'),
                description: prop('og:description') || meta('description'),
                body_excerpt: text.slice(0, 6000),
                script_excerpt: jsonText
            };
        }"""
        data = douyin.cdp_run([{"pageFunction": js_code}], tab=tab, timeout=60)
        payload = douyin.page_function_value(data) or {}
    except Exception as exc:
        raise RuntimeError(
            "Douyin homepage parse failed via CDP. The page may require login, captcha, "
            f"remote-debugging permission, or a site-structure update: {exc}"
        ) from exc
    finally:
        try:
            douyin.close_cdp_tab(tab)
        except Exception:
            pass

    combined = "\n".join(
        str(payload.get(key) or "")
        for key in ["og_title", "title", "description", "body_excerpt", "script_excerpt"]
    )
    blocked = re.search(r"验证码|安全验证|请登录|登录后|访问太频繁|verify|captcha", combined, flags=re.I)
    name = clean_douyin_name(payload.get("og_title") or payload.get("title"))
    if not name:
        name = parse_douyin_name_from_body(payload.get("body_excerpt"))
        if name:
            payload["name_source"] = "douyin_cdp_body"
    if not name:
        match = re.search(r'"nickname"\s*:\s*"([^"]+)"', combined)
        name = clean_douyin_name(match.group(1) if match else "")
    fans_display, fans_number = parse_douyin_stats(combined)
    if blocked and not name:
        raise RuntimeError("Douyin homepage is blocked by login/captcha/risk-control; no cookie was saved.")
    if not name:
        raise RuntimeError("Could not parse Douyin creator name from rendered homepage.")
    return {
        "platform": "douyin",
        "url": homepage,
        "platform_id": sec_uid,
        "name": name,
        "fans_display": fans_display,
        "fans_number": fans_number,
        "field_sources": {
            "博主名称": payload.get("name_source") or "douyin_cdp_dom",
            "主页链接": "input_url",
            "平台用户ID": "url",
            "平台": "detector",
            "是否持续跟踪": "argument_default",
            "最近采集时间": "local_clock",
            "粉丝数显示": "douyin_cdp_dom" if fans_display else "unavailable",
            "粉丝数数字": "douyin_cdp_dom" if fans_number is not None else "unavailable",
        },
        "raw_page_url": payload.get("page_url"),
    }


def clean_xhs_name(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"\s*[-_]\s*小红书.*$", "", text, flags=re.I).strip()
    text = re.sub(r"的个人主页.*$", "", text).strip()
    text = re.sub(r"^小红书\s*[-_]\s*", "", text).strip()
    return text


def parse_stat_near_label(text, labels):
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    label_set = set(labels)
    count_re = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:万|亿|w|W|k|K)?$")
    for index, line in enumerate(lines):
        if line not in label_set:
            continue
        candidates = []
        if index > 0:
            candidates.append(lines[index - 1])
        if index + 1 < len(lines):
            candidates.append(lines[index + 1])
        for candidate in candidates:
            if count_re.match(candidate):
                return candidate, parse_count_value(candidate)
    body = re.sub(r"\s+", " ", str(text or ""))
    for label in labels:
        patterns = [
            rf"([0-9]+(?:\.[0-9]+)?(?:万|亿|w|W|k|K)?)\s*{re.escape(label)}",
            rf"{re.escape(label)}\s*([0-9]+(?:\.[0-9]+)?(?:万|亿|w|W|k|K)?)",
        ]
        for pattern in patterns:
            match = re.search(pattern, body, flags=re.I)
            if match:
                display = match.group(1)
                return display, parse_count_value(display)
    return None, None


def parse_xhs_name_from_body(text):
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    ignored = {"关注", "粉丝", "获赞与收藏", "笔记", "收藏", "点赞", "登录", "搜索"}
    for index, line in enumerate(lines):
        if not re.search(r"小红书号[:：]", line):
            continue
        for candidate in reversed(lines[max(0, index - 5) : index]):
            cleaned = clean_xhs_name(candidate)
            if cleaned and cleaned not in ignored and not re.fullmatch(r"[0-9.]+(?:万|亿)?", cleaned):
                return cleaned
    return ""


def extract_json_string_field(text, names):
    for name in names:
        match = re.search(rf'"{re.escape(name)}"\s*:\s*"((?:\\.|[^"\\])*)"', str(text or ""))
        if match:
            try:
                return json.loads(f'"{match.group(1)}"')
            except Exception:
                return match.group(1)
    return ""


def cdp_proxy_base():
    return "http://127.0.0.1:3456"


def cdp_proxy_eval(base, target_id, expression, *, timeout=60):
    encoded = urllib.parse.quote(str(target_id), safe="")
    result = http_json(
        f"{base}/eval?target={encoded}",
        method="POST",
        data=expression,
        headers={"Content-Type": "text/plain; charset=utf-8"},
        timeout=timeout,
    )
    if isinstance(result, dict) and result.get("error"):
        raise RuntimeError(f"Browser evaluation failed through CDP proxy: {result['error']}")
    if isinstance(result, dict) and "value" in result:
        return result.get("value")
    return result


def fetch_xhs_profile(url):
    user_id, homepage = normalize_xhs_homepage(url)
    navigate_url = url if "xsec_token=" in url else homepage
    base = cdp_proxy_base()
    target_id = None
    try:
        try:
            health = http_json(f"{base}/health", timeout=5)
        except Exception as exc:
            raise RuntimeError(
                f"Shared web-access CDP proxy is not reachable at {base}: {type(exc).__name__}: {exc}. "
                "Start/restore the shared proxy and Chrome debugging authorization; no cookie was saved."
            ) from exc
        if isinstance(health, dict) and health.get("connected") is False:
            raise RuntimeError(f"Shared web-access CDP proxy is running but not connected to Chrome: {health}")
        created = http_json(f"{base}/new?url={urllib.parse.quote(navigate_url, safe='')}", timeout=90)
        target_id = created.get("targetId") if isinstance(created, dict) else None
        if not target_id:
            raise RuntimeError(f"CDP proxy did not return targetId: {created}")
        cdp_proxy_eval(base, target_id, "new Promise(resolve => setTimeout(resolve, 7000)).then(() => true)", timeout=20)
        cdp_proxy_eval(
            base,
            target_id,
            """(() => {
                window.scrollTo(0, Math.min(document.body.scrollHeight || 0, 900));
                return true;
            })()""",
            timeout=30,
        )
        cdp_proxy_eval(base, target_id, "new Promise(resolve => setTimeout(resolve, 1800)).then(() => true)", timeout=20)
        payload = cdp_proxy_eval(
            base,
            target_id,
            r"""(() => {
                const meta = (sel) => document.querySelector(sel)?.content || '';
                const text = document.body?.innerText || '';
                const scripts = [...document.querySelectorAll('script')]
                  .map(s => s.textContent || '')
                  .filter(t => /nickname|userId|fans|follow|liked|collected|redId|小红书号/i.test(t))
                  .slice(0, 8)
                  .join('\n')
                  .slice(0, 20000);
                let state = '';
                for (const key of ['__INITIAL_STATE__', '__APOLLO_STATE__', '__NUXT__']) {
                  try {
                    if (window[key]) state += '\n' + JSON.stringify(window[key]).slice(0, 20000);
                  } catch (e) {}
                }
                return {
                  page_url: location.href,
                  title: document.title || '',
                  og_title: meta('meta[property="og:title"]'),
                  description: meta('meta[name="description"]') || meta('meta[property="og:description"]'),
                  body_excerpt: text.slice(0, 12000),
                  script_excerpt: scripts,
                  state_excerpt: state.slice(0, 20000)
                };
            })()""",
            timeout=90,
        ) or {}
    except Exception as exc:
        raise RuntimeError(
            "Xiaohongshu homepage parse failed via shared web-access CDP. The page may require login, "
            f"captcha/risk-control, or the local CDP proxy may be unavailable: {exc}"
        ) from exc
    finally:
        if target_id:
            try:
                http_json(f"{base}/close?target={urllib.parse.quote(str(target_id), safe='')}", timeout=10)
            except Exception:
                pass

    combined = "\n".join(
        str(payload.get(key) or "")
        for key in ["og_title", "title", "description", "body_excerpt", "script_excerpt", "state_excerpt"]
    )
    blocked = re.search(r"验证码|安全验证|登录后|请登录|访问太频繁|滑块|verify|captcha|risk", combined, flags=re.I)
    name = clean_xhs_name(payload.get("og_title") or payload.get("title"))
    if not name or name in {"小红书", "小红书网页版"}:
        name = parse_xhs_name_from_body(payload.get("body_excerpt"))
    if not name:
        name = clean_xhs_name(extract_json_string_field(combined, ["nickname", "nickName", "name"]))

    fans_display, fans_number = parse_stat_near_label(combined, ["粉丝", "fans", "followers"])
    likes_display, likes_number = parse_stat_near_label(combined, ["获赞与收藏", "获赞和收藏", "获赞收藏"])
    if blocked and not name:
        raise RuntimeError("Xiaohongshu homepage is blocked by login/captcha/risk-control; no cookie was saved.")
    if not name:
        raise RuntimeError("Could not parse Xiaohongshu creator nickname from rendered homepage.")
    return {
        "platform": "xiaohongshu",
        "url": homepage,
        "platform_id": user_id,
        "name": name,
        "fans_display": fans_display,
        "fans_number": fans_number,
        "likes_collects_display": likes_display,
        "likes_collects_number": likes_number,
        "field_sources": {
            "博主名称": "xiaohongshu_cdp_dom",
            "主页链接": "input_url_normalized_without_xsec_token",
            "平台用户ID": "url",
            "平台": "detector",
            "是否持续跟踪": "argument_default",
            "最近采集时间": "local_clock",
            "粉丝数显示": "xiaohongshu_cdp_dom" if fans_display else "unavailable",
            "粉丝数数字": "xiaohongshu_cdp_dom" if fans_number is not None else "unavailable",
            "小红书获赞收藏数显示": "xiaohongshu_cdp_dom" if likes_display else "unavailable",
            "小红书获赞收藏数数字": "xiaohongshu_cdp_dom" if likes_number is not None else "unavailable",
        },
        "raw_page_url": sanitize_url_for_manifest(payload.get("page_url") or ""),
    }


def fetch_profile(url, platform):
    if platform == "bili":
        return fetch_bili_profile(url)
    if platform == "douyin":
        return fetch_douyin_profile(url)
    if platform == "xiaohongshu":
        return fetch_xhs_profile(url)
    if platform == "youtube":
        return fetch_youtube_profile(url)
    raise RuntimeError(f"Unsupported platform: {platform}")


def is_empty(value):
    return value is None or value == "" or value == []


def normalize_name(value):
    return re.sub(r"\s+", "", str(value or "")).lower()


def select_platform_value(field, platforms):
    values = [item for item in platforms if item]
    if field.get("multiple") is True:
        return values
    return values[-1] if values else None


def existing_platforms(row):
    return ps.platform_values(row.get("平台"))


def platform_label(platform):
    return {
        "bili": "B站",
        "douyin": "抖音",
        "xiaohongshu": "小红书",
        "youtube": "YouTube",
    }.get(platform, platform)


def required_fields_for(profile):
    fields = REQUIRED_BY_PLATFORM.get(profile["platform"], [])
    optional = []
    if profile.get("fans_display") is not None:
        optional.append("粉丝数显示")
    if profile.get("fans_number") is not None:
        optional.append("粉丝数数字")
    if profile.get("platform") == "xiaohongshu" and profile.get("likes_collects_display") is not None:
        optional.append("小红书获赞收藏数显示")
    if profile.get("platform") == "xiaohongshu" and profile.get("likes_collects_number") is not None:
        optional.append("小红书获赞收藏数数字")
    if profile.get("cross_platform_identity") is not None:
        optional.append(cross_model.CREATOR_IDENTITY_FIELD)
    if profile.get("collection_strategy") is not None:
        optional.append(cross_model.CREATOR_COLLECTION_STRATEGY_FIELD)
    return fields, optional


def copy_field_spec_as_field(spec):
    field = json.loads(json.dumps(spec, ensure_ascii=False))
    field.setdefault("field_id", field.get("name"))
    return field


def platform_option_spec(label):
    for option in ps.PLATFORM_FIELD_SPEC_MULTI.get("options") or []:
        if isinstance(option, dict) and option.get("name") == label:
            return dict(option)
    return {"name": label, "hue": "Gray", "lightness": "Lighter"}


def ensure_select_option(config, table_id, field_map, field_name, label, *, dry_run):
    field = field_map.get(field_name)
    if not field or field.get("type") != "select":
        return []
    options = field.get("options") or []
    option_names = [item.get("name") for item in options if isinstance(item, dict)]
    if label in option_names:
        return []
    if dry_run:
        updated_field = dict(field)
        updated_field["options"] = options + [platform_option_spec(label)]
        field_map[field_name] = updated_field
        return [label]

    data = bili.run_lark(
        config,
        [
            "+field-get",
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--table-id",
            table_id,
            "--field-id",
            field_name,
        ],
        timeout=60,
    )
    current = (data.get("data") or {}).get("field") or field
    current_options = current.get("options") or []
    if label not in [item.get("name") for item in current_options if isinstance(item, dict)]:
        current_options = current_options + [platform_option_spec(label)]
        payload = {
            "type": "select",
            "name": current.get("name") or field_name,
            "multiple": current.get("multiple") is True,
            "options": current_options,
        }
        bili.run_lark(
            config,
            [
                "+field-update",
                "--as",
                "user",
                "--base-token",
                config["base_token"],
                "--table-id",
                table_id,
                "--field-id",
                current.get("id") or current.get("field_id") or "平台",
                "--json",
                json.dumps(payload, ensure_ascii=False),
                "--yes",
            ],
            timeout=120,
        )
        confirmations = 0
        for attempt in range(1, 8):
            time.sleep(1)
            probe = bili.field_names(config, table_id)
            probe_options = (probe.get(field_name) or {}).get("options") or []
            if label in [item.get("name") for item in probe_options if isinstance(item, dict)]:
                confirmations += 1
                if confirmations >= 2:
                    break
            else:
                confirmations = 0
            print(
                f"[schema] waiting for platform option propagation: "
                f"{label} attempt={attempt}/7"
            )
        if confirmations < 2:
            raise RuntimeError(
                f"Platform option {label!r} was not confirmed after field update"
            )
    refreshed = bili.field_names(config, table_id)
    field_map.clear()
    field_map.update(refreshed)
    return [label]


def ensure_platform_option(config, table_id, field_map, label, *, dry_run):
    return ensure_select_option(
        config,
        table_id,
        field_map,
        "平台",
        label,
        dry_run=dry_run,
    )


def ensure_creator_schema(config, table_id, field_map, profile, *, dry_run):
    required, optional = required_fields_for(profile)
    wanted_names = [name for name in required + optional if name in CREATOR_FIELD_SPECS]
    changes = {"created_fields": [], "dry_run_create_fields": [], "platform_options_added": [], "dry_run_platform_options": []}
    effective = field_map if not dry_run else dict(field_map)
    for name in wanted_names:
        if name in effective:
            continue
        spec = CREATOR_FIELD_SPECS[name]
        if dry_run:
            effective[name] = copy_field_spec_as_field(spec)
            changes["dry_run_create_fields"].append(name)
            continue
        bili.run_lark(
            config,
            [
                "+field-create",
                "--as",
                "user",
                "--base-token",
                config["base_token"],
                "--table-id",
                table_id,
                "--json",
                json.dumps(spec, ensure_ascii=False),
            ],
            timeout=120,
        )
        changes["created_fields"].append(name)
    if changes["created_fields"]:
        refreshed = bili.field_names(config, table_id)
        field_map.clear()
        field_map.update(refreshed)
        effective = field_map

    label = platform_label(profile["platform"])
    added = ensure_platform_option(config, table_id, effective, label, dry_run=dry_run)
    if added:
        key = "dry_run_platform_options" if dry_run else "platform_options_added"
        changes[key].extend(added)
    return effective, {key: value for key, value in changes.items() if value}


def validate_fields(field_map, profile):
    required, _ = required_fields_for(profile)
    missing = [name for name in required if name not in field_map]
    if missing:
        raise RuntimeError("Feishu creator table is missing required fields: " + ", ".join(missing))
    readonly = []
    for name in required:
        if field_map[name].get("type") in {"formula", "lookup", "auto_number"}:
            readonly.append(name)
    if readonly:
        raise RuntimeError("Required fields are readonly and cannot be written: " + ", ".join(readonly))


def build_values(profile, field_map, *, track):
    label = platform_label(profile["platform"])
    values = {
        "博主名称": profile["name"],
        "平台": select_platform_value(field_map["平台"], [label]),
        "主页链接": profile["url"],
        "平台用户ID": profile["platform_id"],
        "是否持续跟踪": bool(track),
        "最近采集时间": now_str(),
    }
    if profile.get("cross_platform_identity") is not None:
        values[cross_model.CREATOR_IDENTITY_FIELD] = profile["cross_platform_identity"]
    if profile.get("collection_strategy") is not None:
        values[cross_model.CREATOR_COLLECTION_STRATEGY_FIELD] = profile["collection_strategy"]
    if profile.get("fans_display") is not None and "粉丝数显示" in field_map:
        values["粉丝数显示"] = profile["fans_display"]
    if profile.get("fans_number") is not None and "粉丝数数字" in field_map:
        values["粉丝数数字"] = profile["fans_number"]
    if profile.get("likes_collects_display") is not None and "小红书获赞收藏数显示" in field_map:
        values["小红书获赞收藏数显示"] = profile["likes_collects_display"]
    if profile.get("likes_collects_number") is not None and "小红书获赞收藏数数字" in field_map:
        values["小红书获赞收藏数数字"] = profile["likes_collects_number"]
    return {name: value for name, value in values.items() if name in field_map}


def merge_patch(existing, desired, field_map, *, overwrite):
    patch = {}
    for name, value in desired.items():
        if name == "平台":
            if existing.get(name) != value:
                patch[name] = value
            continue
        if overwrite or is_empty(existing.get(name)):
            if existing.get(name) != value:
                patch[name] = value
    return patch


def run_lark_with_json(config, table_id, command, payload, *, record_id=None, timeout=120):
    tmp_dir = ROOT / ".tmp-lark"
    tmp_dir.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", dir=tmp_dir, delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False)
        payload_path = Path(handle.name)
    try:
        args = [
            command,
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--table-id",
            table_id,
        ]
        if record_id:
            args.extend(["--record-id", record_id])
        args.extend(["--json", f"@{payload_path.relative_to(ROOT)}"])
        return bili.run_lark(config, args, timeout=timeout)
    finally:
        payload_path.unlink(missing_ok=True)


def create_record(config, table_id, values, *, dry_run):
    fields = list(values.keys())
    row = [values[field] for field in fields]
    if dry_run:
        return "dry_run_record_id", {"fields": fields, "row": row}
    data = None
    for attempt in range(1, 4):
        try:
            data = run_lark_with_json(
                config,
                table_id,
                "+record-batch-create",
                {"fields": fields, "rows": [row]},
            )
            break
        except RuntimeError as exc:
            if "800030005" not in str(exc) or attempt >= 3:
                raise
            print(
                f"[schema] record write saw a not-yet-propagated select option; "
                f"retrying attempt={attempt}/3"
            )
            time.sleep(attempt * 2)
    if data is None:
        raise RuntimeError("record create did not return a result")
    record_ids = data.get("data", {}).get("record_id_list") or []
    if not record_ids:
        raise RuntimeError(f"record create returned no record_id: {json.dumps(data, ensure_ascii=False)[:1000]}")
    return record_ids[0], {"fields": fields, "row": row}


def update_record(config, table_id, record_id, patch, *, dry_run):
    if dry_run:
        return {"record_id": record_id, "patch": patch}
    run_lark_with_json(config, table_id, "+record-upsert", patch, record_id=record_id)
    return {"record_id": record_id, "patch": patch}


def find_existing(profile, rows):
    platform = profile["platform"]
    label = platform_label(platform)
    platform_id = str(profile["platform_id"] or "").strip()
    if platform_id:
        for row in rows:
            if ps.has_platform(row.get("平台"), label) and ps.creator_platform_id(row, label) == platform_id:
                return row, "platform_user_id"
    name_key = normalize_name(profile["name"])
    if not name_key:
        return None, None
    for row in rows:
        if normalize_name(row.get("博主名称")) != name_key:
            continue
        row_platforms = existing_platforms(row)
        if label in row_platforms and not ps.creator_platform_id(row, label):
            return row, "same_name_missing_platform_user_id"
        if not row_platforms and is_empty(row.get("平台用户ID")):
            return row, "same_name_missing_platform"
    return None, None


def load_creator_rows(config, table_id, field_map):
    fields = [field for field in FIELD_SET if field in field_map]
    return bili.list_records(config, table_id, fields)


def process_profile(config, table_id, field_map, rows, profile, args):
    if (
        profile["platform"] == "bili"
        and profile.get("collection_strategy") == cross_model.CREATOR_STRATEGY_METRICS_ONLY
    ):
        raise RuntimeError(
            "Bilibili creator onboarding does not support 仅采集数据; "
            "keep Bilibili as 下载媒体/沿用原流程 or implement a separate metadata-only path first."
        )
    effective_field_map, schema_changes = ensure_creator_schema(
        config, table_id, field_map, profile, dry_run=args.dry_run
    )
    validate_fields(effective_field_map, profile)
    desired = build_values(profile, effective_field_map, track=args.track)
    existing, basis = find_existing(profile, rows)
    base_result = {
        "input_url": profile.get("input_url"),
        "platform": profile["platform"],
        "platform_id": profile["platform_id"],
        "parsed": {
            "name": profile["name"],
            "homepage": profile["url"],
            "fans_display": profile.get("fans_display"),
            "fans_number": profile.get("fans_number"),
            "likes_collects_display": profile.get("likes_collects_display"),
            "likes_collects_number": profile.get("likes_collects_number"),
            "cross_platform_identity": profile.get("cross_platform_identity"),
            "collection_strategy": profile.get("collection_strategy"),
        },
        "field_sources": profile.get("field_sources") or {},
    }
    if schema_changes:
        base_result["schema_changes"] = schema_changes
    if existing:
        patch = merge_patch(existing, desired, effective_field_map, overwrite=args.overwrite)
        record_id = existing["_record_id"]
        base_result.update({"record_id": record_id, "dedupe_basis": basis})
        if not patch:
            base_result["reason"] = "existing_record_no_writable_changes"
            return "skipped", base_result
        update_result = update_record(config, table_id, record_id, patch, dry_run=args.dry_run)
        base_result["patch"] = patch
        base_result["write"] = update_result
        if not args.dry_run:
            existing.update(patch)
        return "updated", base_result

    record_id, create_payload = create_record(config, table_id, desired, dry_run=args.dry_run)
    base_result.update({"record_id": record_id, "dedupe_basis": "new_platform_id", "create": create_payload})
    if not args.dry_run:
        row = dict(desired)
        row["_record_id"] = record_id
        rows.append(row)
    return "created", base_result


def parse_args():
    parser = argparse.ArgumentParser(description="Add creator homepage URLs to the Feishu 博主 table.")
    parser.add_argument("--url", action="append", help="Creator homepage URL. Can be repeated.")
    parser.add_argument("--urls-file", help="Text file with one creator homepage URL per line.")
    parser.add_argument(
        "--platform",
        choices=["auto", "bili", "douyin", "xiaohongshu", "youtube"],
        default="auto",
        help="Platform detector override.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Parse and show intended writes without writing Feishu.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite non-empty fields on existing creators.")
    parser.add_argument(
        "--cross-platform-identity",
        help="Stable identity shared by the same creator's accounts on different platforms.",
    )
    parser.add_argument(
        "--collection-strategy",
        choices=[
            cross_model.CREATOR_STRATEGY_DEFAULT,
            cross_model.CREATOR_STRATEGY_DOWNLOAD,
            cross_model.CREATOR_STRATEGY_METRICS_ONLY,
        ],
        help="Creator-level media policy. Omit to preserve the existing blank/default behavior.",
    )
    track_group = parser.add_mutually_exclusive_group()
    track_group.add_argument("--track", dest="track", action="store_true", default=True)
    track_group.add_argument("--no-track", dest="track", action="store_false")
    parser.add_argument("--max-creators", type=int, default=10, help="Safety limit for URLs in one run.")
    parser.add_argument("--manifest-output", help="Manifest path. Defaults to downloads/manifests/<ts>-add-creators-to-feishu.json.")
    parser.add_argument("--no-manifest", action="store_true", help="Do not write a manifest file.")
    return parser.parse_args()


def main():
    args = parse_args()
    if args.cross_platform_identity is not None:
        args.cross_platform_identity = args.cross_platform_identity.strip()
        if not args.cross_platform_identity:
            raise RuntimeError("--cross-platform-identity must not be blank.")
        if len(args.cross_platform_identity) > 100 or any(
            char in args.cross_platform_identity for char in "\r\n\t"
        ):
            raise RuntimeError(
                "--cross-platform-identity must be a single-line value of at most 100 characters."
            )
    urls = read_urls(args)
    config = bili.load_config()
    table_id = config["tables"]["creators"]["table_id"]
    field_map = bili.field_names(config, table_id)
    rows = load_creator_rows(config, table_id, field_map)
    result = {
        "started_at": now_str(),
        "dry_run": args.dry_run,
        "overwrite": args.overwrite,
        "track": args.track,
        "cross_platform_identity": args.cross_platform_identity,
        "collection_strategy": args.collection_strategy,
        "max_creators": args.max_creators,
        "parsed": [],
        "created": [],
        "updated": [],
        "skipped": [],
        "failed": [],
    }
    for url in urls:
        try:
            platform = detect_platform(url, args.platform)
            profile = fetch_profile(url, platform)
            profile["cross_platform_identity"] = args.cross_platform_identity
            profile["collection_strategy"] = args.collection_strategy
            profile.setdefault("field_sources", {})
            if args.cross_platform_identity is not None:
                profile["field_sources"][cross_model.CREATOR_IDENTITY_FIELD] = "argument"
            if args.collection_strategy is not None:
                profile["field_sources"][cross_model.CREATOR_COLLECTION_STRATEGY_FIELD] = "argument"
            sanitized_url = sanitize_url_for_manifest(url)
            profile["input_url"] = sanitized_url
            result["parsed"].append(
                {
                    "input_url": sanitized_url,
                    "platform": profile["platform"],
                    "platform_id": profile["platform_id"],
                    "name": profile["name"],
                    "homepage": profile["url"],
                    "fans_display": profile.get("fans_display"),
                    "fans_number": profile.get("fans_number"),
                    "likes_collects_display": profile.get("likes_collects_display"),
                    "likes_collects_number": profile.get("likes_collects_number"),
                    "cross_platform_identity": profile.get("cross_platform_identity"),
                    "collection_strategy": profile.get("collection_strategy"),
                }
            )
            category, item = process_profile(config, table_id, field_map, rows, profile, args)
            result[category].append(item)
        except Exception as exc:
            result["failed"].append({"input_url": sanitize_url_for_manifest(url), "error": str(exc)[-2000:]})

    result["ended_at"] = now_str()
    result["summary"] = {
        "parsed": len(result["parsed"]),
        "created": len(result["created"]),
        "updated": len(result["updated"]),
        "skipped": len(result["skipped"]),
        "failed": len(result["failed"]),
    }
    if not args.no_manifest:
        path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-add-creators-to-feishu.json"
        result["manifest_path"] = str(path)
        write_json(path, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
