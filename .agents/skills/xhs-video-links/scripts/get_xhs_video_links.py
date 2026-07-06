import argparse
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


DEFAULT_CDP_CANDIDATES = [
    "http://127.0.0.1:9222",
    "http://[::1]:9222",
    "http://localhost:9222",
]
EXPLORE_URL_RE = re.compile(r"/explore/([^/?#]+)")
URL_OPENER = build_opener(ProxyHandler({}))


def note_id_from_url(url: str) -> str | None:
    match = EXPLORE_URL_RE.search(url)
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


def resolve_cdp_url(cdp_url: str | None) -> str:
    if cdp_url and (cdp_url.startswith("ws://") or cdp_url.startswith("wss://")):
        return cdp_url

    candidates = [cdp_url] if cdp_url else DEFAULT_CDP_CANDIDATES
    failures: list[str] = []

    for candidate in candidates:
        if not candidate:
            continue
        try:
            with URL_OPENER.open(candidate.rstrip("/") + "/json/version", timeout=3) as response:
                payload = json.load(response)
        except (HTTPError, OSError, URLError, json.JSONDecodeError) as exc:
            failures.append(f"{candidate}: {exc}")
            continue

        websocket_url = payload.get("webSocketDebuggerUrl")
        if websocket_url:
            return websocket_url
        failures.append(f"{candidate}: missing webSocketDebuggerUrl")

    raise RuntimeError(
        "No usable Chrome DevTools endpoint found. Start Chrome with --remote-debugging-port=9222.\n"
        + "\n".join(failures)
    )


def collect_explore_links(page, count: int) -> list[str]:
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_selector("a[href*='/explore/']", state="attached", timeout=30000)
    page.wait_for_timeout(1500)
    page.evaluate("window.scrollTo(0, 0)")

    links = page.evaluate(
        """
        () => Array.from(document.querySelectorAll("a[href*='/explore/']"))
            .map((anchor) => {
                const rect = anchor.getBoundingClientRect();
                const parent = anchor.closest(".note-item, section, div") || anchor.parentElement || anchor;
                const parentRect = parent.getBoundingClientRect();
                const visibleRect = rect.width > 0 && rect.height > 0 ? rect : parentRect;
                return {
                    href: anchor.getAttribute("href"),
                    top: visibleRect.top + window.scrollY,
                    left: visibleRect.left + window.scrollX,
                    width: visibleRect.width,
                    height: visibleRect.height,
                };
            })
            .filter((item) => item.href && item.width > 0 && item.height > 0)
            .sort((a, b) => a.top - b.top || a.left - b.left)
            .map((item) => item.href)
        """
    )

    absolute_links = [urljoin(page.url, href) for href in links]
    return unique_note_links(absolute_links)[:count]


def click_note_card(page, note_id: str) -> None:
    rect = page.evaluate(
        """
        (noteId) => {
            const anchor = Array.from(document.querySelectorAll("a[href*='/explore/']"))
                .find((item) => item.getAttribute("href")?.includes(`/explore/${noteId}`));
            if (!anchor) {
                return null;
            }

            const card = anchor.closest(".note-item, section, div") || anchor.parentElement || anchor;
            card.scrollIntoView({ block: "center", inline: "center" });
            const cardRect = card.getBoundingClientRect();
            return {
                x: cardRect.left + cardRect.width / 2,
                y: cardRect.top + Math.min(cardRect.height / 2, 160),
            };
        }
        """,
        note_id,
    )
    if not rect:
        raise RuntimeError(f"Cannot find note card: {note_id}")

    page.wait_for_timeout(300)
    page.mouse.click(rect["x"], rect["y"])


def close_detail_if_open(page) -> None:
    for selector in (".close > .reds-icon", ".close", "[aria-label='关闭']", "[aria-label='Close']"):
        try:
            locator = page.locator(selector).first
            if locator.count() and locator.is_visible(timeout=800):
                locator.click()
                page.wait_for_timeout(500)
                return
        except PlaywrightTimeoutError:
            continue


def verify_links_by_click(page, links: list[str]) -> list[str]:
    verified_links: list[str] = []
    profile_url = page.url

    for original_link in links:
        note_id = note_id_from_url(original_link)
        if not note_id:
            continue

        try:
            click_note_card(page, note_id)
            page.wait_for_url(re.compile(rf".*/explore/{re.escape(note_id)}.*"), timeout=15000)
        except PlaywrightTimeoutError:
            page.wait_for_timeout(1000)

        current_url = page.url
        verified_links.append(current_url if note_id in current_url else original_link)

        close_detail_if_open(page)
        if "/explore/" in page.url:
            page.goto(profile_url, wait_until="domcontentloaded")
            page.wait_for_selector("a[href*='/explore/']", state="attached", timeout=30000)

    return unique_note_links(verified_links)


def parse_args():
    parser = argparse.ArgumentParser(description="Extract Xiaohongshu profile video/note links.")
    parser.add_argument("profile_url", help="Xiaohongshu user profile URL")
    parser.add_argument("--count", type=int, default=2, help="Number of links to extract")
    parser.add_argument("--cdp-url", default=None, help="Chrome DevTools HTTP or websocket URL")
    parser.add_argument("--no-verify-click", action="store_true", help="Do not click cards to capture tokenized URLs")
    return parser.parse_args()


def main():
    args = parse_args()

    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(resolve_cdp_url(args.cdp_url))
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        page.set_default_timeout(30000)

        try:
            page.goto(args.profile_url, wait_until="domcontentloaded")
            links = collect_explore_links(page, args.count)

            if not args.no_verify_click:
                links = verify_links_by_click(page, links)

            for index, link in enumerate(links, start=1):
                print(f"{index}. {link}")
        finally:
            page.close()


if __name__ == "__main__":
    main()
