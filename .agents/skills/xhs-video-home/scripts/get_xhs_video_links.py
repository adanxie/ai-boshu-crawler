import argparse
import re
from urllib.parse import urljoin

from cdp_page import CdpPage, CdpTimeoutError


EXPLORE_URL_RE = re.compile(r"/explore/([^/?#]+)")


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


def collect_explore_links(page, count: int) -> list[str]:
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
    clicked = page.evaluate(
        """
        (selectors) => {
            for (const selector of selectors) {
                const element = document.querySelector(selector);
                if (!element) continue;
                const rect = element.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) continue;
                element.click();
                return true;
            }
            return false;
        }
        """,
        [".close > .reds-icon", ".close", "[aria-label='关闭']", "[aria-label='Close']"],
    )
    if clicked:
        page.wait_for_timeout(500)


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
        except CdpTimeoutError:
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

    with CdpPage.open(args.cdp_url) as page:
        page.set_default_timeout(30000)
        page.goto(args.profile_url, wait_until="domcontentloaded")
        links = collect_explore_links(page, args.count)

        if not args.no_verify_click:
            links = verify_links_by_click(page, links)

        for index, link in enumerate(links, start=1):
            print(f"{index}. {link}")


if __name__ == "__main__":
    main()
