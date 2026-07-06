import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const BVID_RE = /(BV[0-9A-Za-z]{10})/;

function nowIso() {
  return new Date().toISOString();
}

function cleanText(value) {
  return String(value || "").replace(/\s+/g, " ").trim();
}

function normalizeUrl(value) {
  try {
    const url = new URL(String(value || ""));
    url.search = "";
    url.hash = "";
    return url.toString();
  } catch {
    return String(value || "").split("?")[0].split("#")[0];
  }
}

function creatorPageUrl(creator) {
  const explicit = creator.space_url || creator.url || creator.homepage_url || creator["B站主页链接"] || creator["主页链接"];
  if (explicit) {
    const text = String(explicit);
    if (/\/video(?:\/|\?|$)/.test(text)) return text;
    if (/space\.bilibili\.com/.test(text)) return text.replace(/\/?$/, "/video");
    return text;
  }
  if (creator.mid) return `https://space.bilibili.com/${creator.mid}/video`;
  throw new Error(`creator has no Bilibili homepage or mid: ${JSON.stringify(creator)}`);
}

async function safeWaitForLoad(tab, timeoutMs = 30000) {
  try {
    await tab.playwright.waitForLoadState({ state: "domcontentloaded", timeoutMs });
  } catch {
    // Bilibili pages can keep loading long-lived resources; DOM extraction below is the real check.
  }
}

async function settle(tab, ms) {
  await tab.playwright.waitForTimeout(ms);
}

function selectLatestVideos(cards, limit) {
  const sawPin = cards.some((card) => card.is_pinned);
  const source = sawPin ? cards.filter((card) => !card.is_pinned) : cards;
  const selected = source.slice(0, limit).map((card) => ({
    ...card,
    selection_reason: sawPin ? "first_non_pinned_after_skipping_pinned" : "first_visible_no_pin_marker",
  }));
  if (selected.length) return selected;
  return cards.slice(0, limit).map((card) => ({
    ...card,
    selection_reason: "all_visible_candidates_marked_pinned",
  }));
}

async function extractVideoCards(tab) {
  return await tab.playwright.evaluate(() => {
    const bvidRe = /(BV[0-9A-Za-z]{10})/;
    const absolutize = (href) => {
      try {
        const url = new URL(href, location.href);
        url.search = "";
        url.hash = "";
        return url.toString();
      } catch {
        return "";
      }
    };
    const findRoot = (anchor) => {
      let node = anchor;
      for (let i = 0; i < 8 && node; i += 1) {
        const text = (node.innerText || "").trim();
        if (text.length > 5 && node.querySelectorAll?.('a[href*="/video/BV"]').length <= 4) return node;
        node = node.parentElement;
      }
      return anchor;
    };
    const imgSrc = (root) => {
      const img = root?.querySelector?.("img");
      if (!img) return "";
      const srcset = img.getAttribute("srcset") || "";
      return img.currentSrc || img.src || img.getAttribute("data-src") || img.getAttribute("data-lazy-src") || srcset.split(/[ ,]/)[0] || "";
    };
    const cards = [];
    const seen = new Set();
    for (const anchor of document.querySelectorAll('a[href*="/video/BV"]')) {
      const href = anchor.href || anchor.getAttribute("href") || "";
      const match = href.match(bvidRe);
      if (!match || seen.has(match[1])) continue;
      seen.add(match[1]);
      const root = findRoot(anchor);
      const rawText = (root?.innerText || anchor.innerText || "").trim();
      const title = anchor.getAttribute("title") || anchor.getAttribute("aria-label") || rawText.split("\n").find(Boolean) || "";
      const rect = anchor.getBoundingClientRect();
      cards.push({
        bvid: match[1],
        url: absolutize(href),
        title,
        raw_text: rawText,
        cover_url: imgSrc(root || anchor),
        is_pinned: /(^|\n|\s)(置顶|Pinned)(\n|\s|$)/i.test(rawText),
        top: Math.round(rect.top + window.scrollY),
        left: Math.round(rect.left + window.scrollX),
        source: "chrome_anchor",
      });
    }
    return {
      page_url: location.href,
      page_title: document.title || "",
      cards: cards.sort((a, b) => a.top - b.top || a.left - b.left),
      body_excerpt: (document.body?.innerText || "").slice(0, 1200),
    };
  }, undefined, { timeoutMs: 30000 });
}

async function collectCreator(tab, creator, limit) {
  const pageUrl = creatorPageUrl(creator);
  await tab.goto(pageUrl);
  await safeWaitForLoad(tab);
  await settle(tab, 5500);
  await tab.cua.scroll({ x: 500, y: 500, scrollX: 0, scrollY: 900 }).catch(() => null);
  await settle(tab, 1200);
  await tab.cua.scroll({ x: 500, y: 500, scrollX: 0, scrollY: -900 }).catch(() => null);
  await settle(tab, 800);

  let payload = await extractVideoCards(tab);
  if (!(payload.cards || []).length && creator.name) {
    const keyword = encodeURIComponent(`${creator.name} B站`);
    await tab.goto(`https://search.bilibili.com/all?keyword=${keyword}&order=pubdate`);
    await safeWaitForLoad(tab);
    await settle(tab, 4500);
    payload = await extractVideoCards(tab);
    payload.source_fallback = "bilibili_search_pubdate";
  }

  const candidates = (payload.cards || [])
    .map((card, index) => ({
      rank: index + 1,
      bvid: String(card.bvid || ""),
      url: normalizeUrl(card.url || (card.bvid ? `https://www.bilibili.com/video/${card.bvid}/` : "")),
      title: cleanText(card.title || card.raw_text || ""),
      raw_text: cleanText(card.raw_text || ""),
      cover_url: card.cover_url || "",
      is_pinned: Boolean(card.is_pinned),
      source: card.source || payload.source_fallback || "chrome_unknown",
    }))
    .filter((card) => BVID_RE.test(card.bvid));
  const selected = selectLatestVideos(candidates, limit);
  return {
    creator,
    page_url: normalizeUrl(payload.page_url || pageUrl),
    page_title: payload.page_title || "",
    candidates,
    selected,
    source: payload.source_fallback || "chrome_plugin",
  };
}

export async function collectBiliExternalManifest({ tab, creators, limit = 1, outputPath }) {
  if (!tab) throw new Error("tab is required");
  if (!Array.isArray(creators) || creators.length === 0) throw new Error("creators must be a non-empty array");
  if (!outputPath) throw new Error("outputPath is required");

  const manifest = {
    platform: "bili",
    source: "chrome_plugin",
    generated_at: nowIso(),
    parsed: [],
    failures: [],
    summary: {},
  };

  for (const creator of creators) {
    try {
      manifest.parsed.push(await collectCreator(tab, creator, limit));
    } catch (error) {
      manifest.failures.push({
        creator,
        error: String(error?.message || error).slice(-3000),
        time: nowIso(),
      });
    }
  }

  const selected = manifest.parsed.reduce((sum, item) => sum + (item.selected || []).length, 0);
  manifest.summary = {
    creators: creators.length,
    parsed: manifest.parsed.length,
    selected,
    failures: manifest.failures.length,
  };

  await mkdir(path.dirname(outputPath), { recursive: true });
  await writeFile(outputPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  return { outputPath, manifest, summary: manifest.summary };
}

export { collectCreator, creatorPageUrl, extractVideoCards, selectLatestVideos };
