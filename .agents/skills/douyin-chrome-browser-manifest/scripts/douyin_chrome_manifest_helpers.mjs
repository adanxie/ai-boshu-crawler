import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const MEDIA_RE = /media-(video|audio)|mime_type=video_mp4|v\d+-web\.douyinvod\.com|douyinvod\.com|byteimg\.com\/obj\//i;

function nowIso() {
  return new Date().toISOString();
}

function cleanText(value) {
  return String(value || "").replace(/\s+/g, " ").trim();
}

function cleanTitle(value) {
  const lines = String(value || "")
    .split(/\r?\n/)
    .map((line) => cleanText(line))
    .filter(Boolean)
    .filter((line) => !["置顶", "Pinned"].includes(line))
    .filter((line) => !/^[\d.,万wW]+$/.test(line));
  return lines[0] || "";
}

function extractAwemeId(url) {
  const match = String(url || "").match(/\/video\/(\d+)/);
  return match ? match[1] : "";
}

function selectLatestCards(cards, limit) {
  const selected = [];
  const sawPinMarker = cards.some((card) => card.is_pinned);
  for (const card of cards) {
    if (card.is_pinned) continue;
    selected.push({
      ...card,
      selection_reason: sawPinMarker ? "first_non_pinned_after_skipping_pinned" : "first_visible_no_pin_marker",
    });
    if (selected.length >= limit) return selected;
  }
  return cards.slice(0, limit).map((card) => ({ ...card, selection_reason: "all_visible_candidates_marked_pinned" }));
}

async function safeWaitForLoad(tab, timeoutMs = 30000) {
  try {
    await tab.playwright.waitForLoadState({ state: "domcontentloaded", timeoutMs });
  } catch {
    // Douyin is a long-lived SPA; DOM extraction below is the real check.
  }
}

async function settle(tab, timeoutMs) {
  await tab.playwright.waitForTimeout(timeoutMs);
}

async function extractCreatorCards(tab) {
  return await tab.playwright.evaluate(() => {
    const absolutize = (href) => {
      try {
        return new URL(href, location.href).href.split("?")[0];
      } catch {
        return "";
      }
    };
    const imgSrc = (root) => {
      const img = root?.querySelector?.("img");
      if (!img) return "";
      const srcset = img.getAttribute("srcset") || "";
      return img.currentSrc || img.src || img.getAttribute("data-src") || img.getAttribute("data-lazy-src") || srcset.split(/[ ,]/)[0] || "";
    };
    const cardRoot = (a) => {
      let node = a;
      for (let i = 0; i < 7 && node; i += 1) {
        const text = (node.innerText || "").trim();
        if (text.length > 8 && node.querySelectorAll?.('a[href*="/video/"]').length <= 3) return node;
        node = node.parentElement;
      }
      return a;
    };
    const cards = [];
    const seen = new Set();
    for (const a of document.querySelectorAll('a[href*="/video/"]')) {
      const videoUrl = absolutize(a.href || a.getAttribute("href") || "");
      const match = videoUrl.match(/\/video\/(\d+)/);
      if (!match || seen.has(match[1])) continue;
      seen.add(match[1]);
      const root = cardRoot(a);
      const text = (root?.innerText || a.innerText || a.getAttribute("aria-label") || "").trim();
      const title = a.getAttribute("title") || a.getAttribute("aria-label") || text.split("\n").find(Boolean) || document.title || "";
      const rect = a.getBoundingClientRect();
      cards.push({
        aweme_id: match[1],
        video_url: videoUrl,
        title,
        raw_text: text,
        cover_url: imgSrc(root || a),
        is_pinned: /(^|\n|\s)(置顶|Pinned)(\n|\s|$)/i.test(text),
        source: "chrome_anchor",
        top: Math.round(rect.top + window.scrollY),
        left: Math.round(rect.left + window.scrollX),
      });
    }
    if (cards.length === 0) {
      const html = document.documentElement.innerHTML;
      const re = /https?:\\?\/?\\?\/www\.douyin\.com\\?\/video\\?\/(\d+)/g;
      let match;
      while ((match = re.exec(html)) && cards.length < 20) {
        if (seen.has(match[1])) continue;
        seen.add(match[1]);
        cards.push({
          aweme_id: match[1],
          video_url: `https://www.douyin.com/video/${match[1]}`,
          title: document.title || "",
          raw_text: "",
          cover_url: "",
          is_pinned: false,
          source: "chrome_html_regex",
          top: cards.length,
          left: 0,
        });
      }
    }
    return {
      page_url: location.href,
      page_title: document.title || "",
      cards: cards.sort((a, b) => a.top - b.top || a.left - b.left),
      body_excerpt: (document.body?.innerText || "").slice(0, 800),
    };
  }, undefined, { timeoutMs: 30000 });
}

async function readRuntimeValue(cdp, expression, timeoutMs = 20000) {
  const result = await cdp.send(
    "Runtime.evaluate",
    {
      expression,
      returnByValue: true,
      awaitPromise: true,
    },
    { timeoutMs },
  );
  return result?.result?.value;
}

function normalizeMediaResources(events) {
  const seen = new Set();
  const resources = [];
  for (const event of events || []) {
    const params = event.params || {};
    const response = params.response || {};
    const url = response.url || params.request?.url || "";
    if (!url || seen.has(url) || !MEDIA_RE.test(url)) continue;
    seen.add(url);
    const lower = url.toLowerCase();
    let kind = "unknown";
    if (lower.includes("media-audio")) kind = "audio";
    else if (lower.includes("media-video") || lower.includes("mime_type=video_mp4") || lower.includes("douyinvod")) kind = "video";
    const brMatch = url.match(/[?&]br=(\d+)/);
    resources.push({
      url,
      kind,
      br: brMatch ? Number(brMatch[1]) : 0,
      mime_type: response.mimeType || "",
      status: response.status || null,
    });
  }
  return resources;
}

function normalizePerformanceUrls(urls) {
  return normalizeMediaResources(
    (urls || []).map((url, sequence) => ({
      sequence,
      params: {
        response: {
          url,
          status: null,
          mimeType: "",
        },
      },
    })),
  );
}

async function collectNetworkMedia(tab, cdp) {
  await cdp.send("Network.enable", {}, { timeoutMs: 10000 });
  await cdp.send("Runtime.enable", {}, { timeoutMs: 10000 });
  const start = await cdp.readEvents({ methods: ["Network.responseReceived"], limit: 1, timeoutMs: 1000 }).catch(() => ({ cursor: undefined }));

  await cdp
    .send(
      "Runtime.evaluate",
      {
        expression:
          "(() => { const v = document.querySelector('video'); if (!v) return false; v.muted = true; const p = v.play && v.play(); if (p && p.catch) p.catch(() => {}); return true; })()",
        awaitPromise: true,
        returnByValue: true,
      },
      { timeoutMs: 10000 },
    )
    .catch(() => null);
  await settle(tab, 4000);

  const first = await cdp
    .readEvents({
      afterSequence: start.cursor,
      methods: ["Network.responseReceived"],
      limit: 1000,
      timeoutMs: 5000,
    })
    .catch(() => ({ events: [], cursor: start.cursor, hasMore: false }));
  let events = first.events || [];
  let cursor = first.cursor;
  let hasMore = first.hasMore;
  while (hasMore) {
    const page = await cdp.readEvents({
      afterSequence: cursor,
      methods: ["Network.responseReceived"],
      limit: 1000,
      timeoutMs: 1000,
    });
    events = events.concat(page.events || []);
    cursor = page.cursor;
    hasMore = page.hasMore;
  }
  const eventResources = normalizeMediaResources(events);
  const performanceUrls = await readRuntimeValue(
    cdp,
    `(() => {
      const perf = globalThis.performance;
      if (!perf || !perf.getEntriesByType) return [];
      return [...new Set(
        perf.getEntriesByType('resource')
          .map((entry) => entry && entry.name)
          .filter(Boolean)
      )];
    })()`,
    10000,
  ).catch(() => []);
  const merged = [...eventResources, ...normalizePerformanceUrls(performanceUrls)];
  const seen = new Set();
  return merged.filter((item) => {
    if (!item.url || seen.has(item.url)) return false;
    seen.add(item.url);
    return true;
  });
}

async function collectVideoDetails(tab, selected) {
  await tab.goto(selected.video_url);
  await safeWaitForLoad(tab);
  await settle(tab, 6500);

  const cdp = await tab.capabilities.get("cdp");
  await cdp.send("Runtime.enable", {}, { timeoutMs: 10000 });
  const pageMetadata = await readRuntimeValue(
    cdp,
    `(() => {
      const meta = (name) => document.querySelector('meta[name="' + name + '"]')?.content || '';
      const prop = (name) => document.querySelector('meta[property="' + name + '"]')?.content || '';
      const video = document.querySelector('video');
      return {
        page_url: location.href,
        title: prop('og:title') || meta('twitter:title') || document.title || '',
        description: prop('og:description') || meta('description') || '',
        cover_url: prop('og:image') || meta('twitter:image') || '',
        body_excerpt: (document.body?.innerText || '').slice(0, 2000),
        video_current_src: video?.currentSrc || video?.src || ''
      };
    })()`,
  );

  let mediaResources = [];
  let videoUrl = pageMetadata?.video_current_src || "";
  let audioUrl = null;
  let mode = "chrome_plugin_currentSrc";

  if (!videoUrl || videoUrl.startsWith("blob:")) {
    mediaResources = await collectNetworkMedia(tab, cdp);
    const videos = mediaResources.filter((item) => item.kind === "video");
    const audios = mediaResources.filter((item) => item.kind === "audio");
    videos.sort((a, b) => (b.br || 0) - (a.br || 0));
    audios.sort((a, b) => (b.br || 0) - (a.br || 0));
    videoUrl = videos[0]?.url || "";
    audioUrl = audios[0]?.url || null;
    mode = "chrome_plugin_network";
  }

  return {
    page_metadata: pageMetadata || {},
    stream_info: videoUrl
      ? {
          mode,
          video_url: videoUrl,
          audio_url: audioUrl,
          media_resources: mediaResources,
          page_metadata: pageMetadata || {},
          source: "chrome_plugin",
        }
      : null,
  };
}

async function collectCreator(tab, creator, limit) {
  if (!creator?.url) throw new Error(`creator has no url: ${JSON.stringify(creator)}`);
  await tab.goto("https://www.douyin.com");
  await safeWaitForLoad(tab);
  await settle(tab, 2500);
  await tab.goto(creator.url);
  await safeWaitForLoad(tab);
  await settle(tab, 8000);
  await tab.cua.scroll({ x: 500, y: 500, scrollX: 0, scrollY: 1200 });
  await settle(tab, 2500);
  await tab.cua.scroll({ x: 500, y: 500, scrollX: 0, scrollY: -1200 });
  await settle(tab, 1000);

  const payload = await extractCreatorCards(tab);
  const candidates = (payload.cards || [])
    .map((card, index) => ({
      rank: index + 1,
      aweme_id: String(card.aweme_id || ""),
      video_url: card.video_url || (card.aweme_id ? `https://www.douyin.com/video/${card.aweme_id}` : ""),
      title: cleanTitle(card.title || card.raw_text || payload.page_title),
      raw_text: card.raw_text || "",
      cover_url: card.cover_url || "",
      is_pinned: Boolean(card.is_pinned),
      source: card.source || "chrome_unknown",
    }))
    .filter((card) => card.aweme_id);
  const selected = selectLatestCards(candidates, limit);
  for (const item of selected) {
    const details = await collectVideoDetails(tab, item);
    item.page_metadata = details.page_metadata;
    if (details.page_metadata?.title && !item.title) item.title = cleanTitle(details.page_metadata.title);
    if (details.page_metadata?.cover_url && !item.cover_url) item.cover_url = details.page_metadata.cover_url;
    if (details.stream_info) item.stream_info = details.stream_info;
  }

  return {
    creator,
    page_url: payload.page_url || creator.url,
    page_title: payload.page_title || "",
    candidates,
    selected,
    source: "chrome_plugin",
  };
}

export async function collectDouyinExternalManifest({ tab, creators, limit = 1, outputPath }) {
  if (!tab) throw new Error("tab is required");
  if (!Array.isArray(creators) || creators.length === 0) throw new Error("creators must be a non-empty array");
  if (!outputPath) throw new Error("outputPath is required");

  const manifest = {
    platform: "douyin",
    source: "chrome_plugin",
    generated_at: nowIso(),
    parsed: [],
    failures: [],
    summary: {},
  };

  for (const creator of creators) {
    try {
      const parsed = await collectCreator(tab, creator, limit);
      manifest.parsed.push(parsed);
    } catch (error) {
      manifest.failures.push({
        creator,
        error: String(error?.message || error).slice(-3000),
        time: nowIso(),
      });
    }
  }

  let selectedCount = 0;
  let withStreamCount = 0;
  for (const parsed of manifest.parsed) {
    for (const item of parsed.selected || []) {
      selectedCount += 1;
      if (item.stream_info?.video_url) withStreamCount += 1;
    }
  }
  manifest.summary = {
    creators: creators.length,
    parsed: manifest.parsed.length,
    selected: selectedCount,
    with_stream: withStreamCount,
    failures: manifest.failures.length,
  };

  await mkdir(path.dirname(outputPath), { recursive: true });
  await writeFile(outputPath, JSON.stringify(manifest, null, 2), "utf8");
  return { outputPath, manifest, summary: manifest.summary };
}

export { collectCreator, collectVideoDetails, extractAwemeId, selectLatestCards };
