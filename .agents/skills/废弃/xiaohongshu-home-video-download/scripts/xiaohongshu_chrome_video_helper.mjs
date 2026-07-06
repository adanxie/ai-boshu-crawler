import { mkdir, writeFile } from "node:fs/promises";
import { createWriteStream } from "node:fs";
import path from "node:path";
import { pipeline } from "node:stream/promises";

const NOTE_ID_RE = /(?:\/explore\/|\/discovery\/item\/)([0-9a-fA-F]{20,32})/;
const XHS_MEDIA_RE = /\.mp4(?:\?|$)|sns-video|xhscdn|xhs.*video|video_mp4|vod/i;

function nowIso() {
  return new Date().toISOString();
}

function cleanText(value) {
  return String(value || "").replace(/\s+/g, " ").trim();
}

function sanitizeUrl(value) {
  if (!value) return "";
  try {
    const url = new URL(String(value));
    url.search = "";
    url.hash = "";
    return url.toString();
  } catch {
    return String(value).split("?")[0].split("#")[0];
  }
}

function creatorUrl(creator) {
  return creator.url || creator.homepage_url || creator.xiaohongshu_url || creator["小红书主页链接"] || creator["主页链接"] || creator.profile_url || "";
}

function noteIdOf(value) {
  const text = String(value || "");
  const direct = text.match(NOTE_ID_RE);
  if (direct) return direct[1];
  const all = [...text.matchAll(/\b([0-9a-fA-F]{20,32})\b/g)].map((match) => match[1]);
  return all.length ? all[all.length - 1] : "";
}

function noteCreatedAtMs(noteId) {
  if (!/^[0-9a-fA-F]{8}/.test(noteId || "")) return null;
  const seconds = Number.parseInt(noteId.slice(0, 8), 16);
  if (!Number.isFinite(seconds)) return null;
  const ms = seconds * 1000;
  const min = Date.UTC(2013, 0, 1);
  const max = Date.now() + 86400000;
  return ms >= min && ms <= max ? ms : null;
}

async function safeWaitForLoad(tab, timeoutMs = 30000) {
  try {
    await tab.playwright.waitForLoadState({ state: "domcontentloaded", timeoutMs });
  } catch {
    // Xiaohongshu can keep the SPA busy; extraction below decides success.
  }
}

async function settle(tab, ms) {
  await tab.playwright.waitForTimeout(ms);
}

async function readRuntimeValue(cdp, expression, timeoutMs = 30000) {
  const result = await cdp.send(
    "Runtime.evaluate",
    { expression, awaitPromise: true, returnByValue: true },
    { timeoutMs },
  );
  if (result?.exceptionDetails) {
    const message = result.exceptionDetails.exception?.description || result.exceptionDetails.text || "Runtime.evaluate failed";
    throw new Error(message);
  }
  return result?.result?.value;
}

async function downloadFile(url, outputPath) {
  const response = await fetch(url, {
    headers: {
      "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome Safari/537.36",
      referer: "https://www.xiaohongshu.com/",
    },
  });
  if (!response.ok || !response.body) {
    throw new Error(`download failed with HTTP ${response.status}`);
  }
  await mkdir(path.dirname(outputPath), { recursive: true });
  await pipeline(response.body, createWriteStream(outputPath));
  return outputPath;
}

function summarizeMediaUrl(url) {
  try {
    const parsed = new URL(url);
    return {
      host: parsed.host,
      pathname_tail: parsed.pathname.split("/").slice(-2).join("/"),
      has_query: Boolean(parsed.search),
    };
  } catch {
    return { host: "", pathname_tail: "", has_query: false };
  }
}

async function extractProfileCandidates(tab) {
  return await tab.playwright.evaluate(() => {
    const noteRe = /(?:\/explore\/|\/discovery\/item\/)([0-9a-fA-F]{20,32})/;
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
    const rootOf = (anchor) => {
      let node = anchor;
      for (let i = 0; i < 8 && node; i += 1) {
        const text = (node.innerText || "").trim();
        if (text.length > 4 && node.querySelectorAll?.('a[href*="/explore/"],a[href*="/discovery/item/"]').length <= 4) return node;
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
    const candidates = [];
    const seen = new Set();
    for (const anchor of document.querySelectorAll('a[href*="/explore/"],a[href*="/discovery/item/"]')) {
      const href = anchor.href || anchor.getAttribute("href") || "";
      const match = href.match(noteRe);
      if (!match || seen.has(match[1])) continue;
      seen.add(match[1]);
      const root = rootOf(anchor);
      const rawText = (root?.innerText || anchor.innerText || anchor.getAttribute("aria-label") || "").trim();
      const html = root?.innerHTML || "";
      const rect = anchor.getBoundingClientRect();
      candidates.push({
        note_id: match[1],
        note_url: absolutize(href),
        title: anchor.getAttribute("title") || anchor.getAttribute("aria-label") || rawText.split("\n").find(Boolean) || "",
        raw_text: rawText,
        cover_url: imgSrc(root || anchor),
        video_marker: /视频|播放|play|video/i.test(rawText + " " + html),
        is_pinned: /(^|\n|\s)(置顶|Pinned)(\n|\s|$)/i.test(rawText),
        top: Math.round(rect.top + window.scrollY),
        left: Math.round(rect.left + window.scrollX),
        source: "chrome_anchor",
      });
    }
    const bodyText = document.body?.innerText || "";
    const stateText = `${location.href || ""}\n${document.title || ""}\n${bodyText}`;
    return {
      page_url: location.href,
      page_title: document.title || "",
      candidates: candidates.sort((a, b) => a.top - b.top || a.left - b.left),
      page_state: {
        security_prompt: /website-login\/captcha|Security Verification|安全验证|验证码|访问过于频繁|请求过于频繁|Requests? too frequent/i.test(stateText),
        body_excerpt: bodyText.slice(0, 1000),
      },
    };
  }, undefined, { timeoutMs: 30000 });
}

function normalizeMediaResources(eventsOrUrls) {
  const seen = new Set();
  const out = [];
  for (const item of eventsOrUrls || []) {
    const response = item?.params?.response || {};
    const url = typeof item === "string" ? item : response.url || item?.params?.request?.url || "";
    if (!url || seen.has(url) || !XHS_MEDIA_RE.test(url)) continue;
    seen.add(url);
    out.push({
      url,
      status: response.status || null,
      mime_type: response.mimeType || "",
      summary: summarizeMediaUrl(url),
    });
  }
  return out;
}

async function collectNetworkMedia(tab, cdp) {
  await cdp.send("Network.enable", {}, { timeoutMs: 10000 }).catch(() => null);
  const start = await cdp.readEvents({ methods: ["Network.responseReceived"], limit: 1, timeoutMs: 1000 }).catch(() => ({ cursor: undefined }));
  await readRuntimeValue(
    cdp,
    `(() => {
      const video = document.querySelector('video');
      if (!video) return false;
      video.muted = true;
      const p = video.play && video.play();
      if (p && p.catch) p.catch(() => {});
      return true;
    })()`,
    10000,
  ).catch(() => null);
  await settle(tab, 4500);
  const page = await cdp.readEvents({
    afterSequence: start.cursor,
    methods: ["Network.responseReceived"],
    limit: 1000,
    timeoutMs: 5000,
  }).catch(() => ({ events: [] }));
  const eventResources = normalizeMediaResources(page.events || []);
  const performanceUrls = await readRuntimeValue(
    cdp,
    `(() => [...new Set((performance.getEntriesByType('resource') || []).map((entry) => entry.name).filter(Boolean))])()`,
    10000,
  ).catch(() => []);
  const merged = [...eventResources, ...normalizeMediaResources(performanceUrls)];
  const seen = new Set();
  return merged.filter((item) => {
    if (seen.has(item.url)) return false;
    seen.add(item.url);
    return true;
  });
}

async function collectNoteDetails(tab, note, { outputRoot, downloadMedia = false, persistMediaUrls = false }) {
  await tab.goto(note.note_url);
  await safeWaitForLoad(tab);
  await settle(tab, 5000);
  const cdp = await tab.capabilities.get("cdp");
  await cdp.send("Runtime.enable", {}, { timeoutMs: 10000 });
  const page = await readRuntimeValue(
    cdp,
    `(() => {
      const meta = (name) => document.querySelector('meta[name="' + name + '"]')?.content || '';
      const prop = (name) => document.querySelector('meta[property="' + name + '"]')?.content || '';
      const video = document.querySelector('video');
      const bodyText = document.body?.innerText || '';
      const stateText = (location.href || '') + '\\n' + (document.title || '') + '\\n' + bodyText;
      return {
        page_url: location.href,
        title: prop('og:title') || meta('twitter:title') || document.title || '',
        description: prop('og:description') || meta('description') || '',
        cover_url: prop('og:image') || meta('twitter:image') || '',
        author: document.querySelector('[class*="author"],[class*="user"]')?.innerText || '',
        body_excerpt: bodyText.slice(0, 1800),
        security_prompt: /website-login\\/captcha|Security Verification|安全验证|验证码|访问过于频繁|请求过于频繁|Requests? too frequent/i.test(stateText),
        video_current_src: video?.currentSrc || video?.src || '',
        has_video_element: Boolean(video)
      };
    })()`,
    20000,
  );
  if (page?.security_prompt) {
    return { page_metadata: page, stream_info: null, local_files: [], failure: "security_or_frequency_prompt" };
  }
  const mediaResources = await collectNetworkMedia(tab, cdp);
  let videoUrl = page?.video_current_src && !String(page.video_current_src).startsWith("blob:")
    ? page.video_current_src
    : mediaResources[0]?.url || "";
  const streamInfo = videoUrl
    ? {
        mode: page?.video_current_src && !String(page.video_current_src).startsWith("blob:") ? "chrome_video_current_src" : "chrome_network",
        has_video_url: true,
        video_url: persistMediaUrls ? videoUrl : undefined,
        media_resources: persistMediaUrls ? mediaResources : mediaResources.map((item) => ({
          status: item.status,
          mime_type: item.mime_type,
          summary: item.summary,
        })),
        source: "chrome_plugin",
      }
    : null;
  const localFiles = [];
  const noteDir = outputRoot ? path.resolve(outputRoot, note.note_id) : null;
  if (downloadMedia && videoUrl && noteDir) {
    const mediaPath = path.join(noteDir, `${note.note_id}.mp4`);
    await downloadFile(videoUrl, mediaPath);
    localFiles.push({ type: "video", path: mediaPath, name: path.basename(mediaPath) });
  }
  if (downloadMedia && (page.cover_url || note.cover_url) && noteDir) {
    const coverUrl = page.cover_url || note.cover_url;
    try {
      const coverPath = path.join(noteDir, `${note.note_id}-cover.jpg`);
      await downloadFile(coverUrl, coverPath);
      localFiles.push({ type: "cover", path: coverPath, name: path.basename(coverPath) });
    } catch {
      // Cover download is useful but not required for video selection.
    }
  }
  if (noteDir) {
    const contentText = [
      cleanText(page?.title || note.title || ""),
      cleanText(page?.description || note.raw_text || ""),
    ].filter(Boolean).join("\n\n");
    const contentPath = path.join(noteDir, "note-content.txt");
    const snapshot = {
      source: "chrome_plugin",
      captured_at: nowIso(),
      note_id: note.note_id,
      note_url: sanitizeUrl(note.note_url),
      title: cleanText(page?.title || note.title || ""),
      author: cleanText(page?.author || ""),
      content: cleanText(page?.description || note.raw_text || ""),
      cover_url: sanitizeUrl(page?.cover_url || note.cover_url || ""),
      inferred_created_at: note.created_at_ms ? new Date(note.created_at_ms).toISOString() : null,
      type: streamInfo ? "video" : "unknown",
      media_files: localFiles,
      stream_info: streamInfo,
      page_metadata: {
        page_url: sanitizeUrl(page?.page_url || note.note_url),
        title: cleanText(page?.title || ""),
        has_video_element: Boolean(page?.has_video_element),
        security_prompt: Boolean(page?.security_prompt),
      },
    };
    await mkdir(noteDir, { recursive: true });
    await writeFile(contentPath, contentText ? `${contentText}\n` : "", "utf8");
    await writeFile(path.join(noteDir, "note-snapshot.json"), `${JSON.stringify(snapshot, null, 2)}\n`, "utf8");
    return {
      page_metadata: page,
      stream_info: streamInfo,
      local_files: localFiles,
      note_dir: noteDir,
      snapshot_file: path.join(noteDir, "note-snapshot.json"),
      content_path: contentPath,
    };
  }
  return { page_metadata: page, stream_info: streamInfo, local_files: localFiles };
}

async function collectCreator(tab, creator, { limit, outputRoot, downloadMedia, persistMediaUrls }) {
  const url = creatorUrl(creator);
  if (!url) throw new Error(`creator has no Xiaohongshu homepage: ${JSON.stringify(creator)}`);
  await tab.goto("https://www.xiaohongshu.com");
  await safeWaitForLoad(tab);
  await settle(tab, 1500);
  await tab.goto(url);
  await safeWaitForLoad(tab);
  await settle(tab, 6500);
  await tab.cua.scroll({ x: 500, y: 500, scrollX: 0, scrollY: 1200 }).catch(() => null);
  await settle(tab, 1800);
  await tab.cua.scroll({ x: 500, y: 500, scrollX: 0, scrollY: -1200 }).catch(() => null);
  await settle(tab, 1000);

  const payload = await extractProfileCandidates(tab);
  if (payload.page_state?.security_prompt) {
    throw new Error("Xiaohongshu page shows Security Verification or request-frequency protection");
  }
  const candidates = (payload.candidates || [])
    .map((item, index) => {
      const createdAtMs = noteCreatedAtMs(item.note_id);
      return {
        rank: index + 1,
        note_id: item.note_id,
        note_url: sanitizeUrl(item.note_url),
        title: cleanText(item.title || item.raw_text || ""),
        raw_text: cleanText(item.raw_text || ""),
        cover_url: sanitizeUrl(item.cover_url || ""),
        video_marker: Boolean(item.video_marker),
        is_pinned: Boolean(item.is_pinned),
        created_at_ms: createdAtMs,
        inferred_created_at: createdAtMs ? new Date(createdAtMs).toISOString() : null,
        source: item.source || "chrome_anchor",
      };
    })
    .filter((item) => item.note_id && item.note_url)
    .sort((a, b) => (b.created_at_ms || 0) - (a.created_at_ms || 0) || a.rank - b.rank);

  const selected = [];
  const failures = [];
  for (const candidate of candidates.slice(0, Math.max(8, limit * 4))) {
    if (selected.length >= limit) break;
    try {
      const details = await collectNoteDetails(tab, candidate, { outputRoot, downloadMedia, persistMediaUrls });
      if (details.failure) {
        failures.push({ note_id: candidate.note_id, error: details.failure });
        continue;
      }
      if (!details.stream_info) continue;
      selected.push({
        ...candidate,
        title: cleanText(details.page_metadata?.title || candidate.title),
        note_url: sanitizeUrl(details.page_metadata?.page_url || candidate.note_url),
        cover_url: sanitizeUrl(details.page_metadata?.cover_url || candidate.cover_url),
        page_metadata: {
          page_url: sanitizeUrl(details.page_metadata?.page_url || candidate.note_url),
          title: cleanText(details.page_metadata?.title || ""),
          has_video_element: Boolean(details.page_metadata?.has_video_element),
        },
        stream_info: details.stream_info,
        local_files: details.local_files,
        note_dir: details.note_dir,
        snapshot_file: details.snapshot_file,
        content_path: details.content_path,
        selection_reason: "newest_note_id_timestamp_with_video_stream",
      });
    } catch (error) {
      failures.push({ note_id: candidate.note_id, error: String(error?.message || error).slice(-1000) });
    }
  }

  return {
    creator,
    page_url: sanitizeUrl(payload.page_url || url),
    page_title: payload.page_title || "",
    candidates,
    selected,
    failures,
    source: "chrome_plugin",
  };
}

export async function collectXiaohongshuChromeVideoManifest({ tab, creators, limit = 1, outputPath, outputRoot, downloadMedia = false, persistMediaUrls = false }) {
  if (!tab) throw new Error("tab is required");
  if (!Array.isArray(creators) || creators.length === 0) throw new Error("creators must be a non-empty array");
  if (!outputPath) throw new Error("outputPath is required");
  const manifest = {
    platform: "xiaohongshu",
    source: "chrome_plugin",
    generated_at: nowIso(),
    output_root: outputRoot ? path.resolve(outputRoot) : null,
    download_media: Boolean(downloadMedia),
    parsed: [],
    failures: [],
    summary: {},
  };
  for (const creator of creators) {
    try {
      const parsed = await collectCreator(tab, creator, { limit, outputRoot, downloadMedia, persistMediaUrls });
      manifest.parsed.push(parsed);
      for (const failure of parsed.failures || []) {
        manifest.failures.push({ creator, ...failure, time: nowIso() });
      }
    } catch (error) {
      manifest.failures.push({
        creator,
        error: String(error?.message || error).slice(-3000),
        time: nowIso(),
      });
    }
  }
  const selected = manifest.parsed.reduce((sum, item) => sum + (item.selected || []).length, 0);
  const downloaded = manifest.parsed.reduce(
    (sum, item) => sum + (item.selected || []).filter((note) => (note.local_files || []).some((file) => file.type === "video")).length,
    0,
  );
  manifest.summary = {
    creators: creators.length,
    parsed: manifest.parsed.length,
    selected,
    downloaded,
    failures: manifest.failures.length,
  };
  await mkdir(path.dirname(outputPath), { recursive: true });
  await writeFile(outputPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  return { outputPath, manifest, summary: manifest.summary };
}

export { collectCreator, collectNoteDetails, extractProfileCandidates, noteCreatedAtMs, sanitizeUrl };
