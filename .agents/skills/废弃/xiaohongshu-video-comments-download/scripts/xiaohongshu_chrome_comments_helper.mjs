import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const NOTE_ID_RE = /(?:\/explore\/|\/discovery\/item\/)([0-9a-fA-F]{20,32})|\b([0-9a-fA-F]{20,32})\b/;

function nowIso() {
  return new Date().toISOString();
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function noteIdOf(value) {
  const text = String(value || "");
  const direct = text.match(/(?:\/explore\/|\/discovery\/item\/)([0-9a-fA-F]{20,32})/);
  if (direct) return direct[1];
  const all = [...text.matchAll(/\b([0-9a-fA-F]{20,32})\b/g)].map((match) => match[1]);
  return all.length ? all[all.length - 1] : "";
}

function noteUrlOf(input) {
  if (typeof input === "object" && (input.note_url || input.url)) return String(input.note_url || input.url);
  const text = String(input || "");
  if (/^https?:\/\//i.test(text)) return text;
  const noteId = noteIdOf(text);
  if (!noteId) throw new Error(`Could not extract Xiaohongshu note id from ${text.slice(0, 120)}`);
  return `https://www.xiaohongshu.com/explore/${noteId}`;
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

async function safeWaitForLoad(tab, timeoutMs = 30000) {
  try {
    await tab.playwright.waitForLoadState({ state: "domcontentloaded", timeoutMs });
  } catch {
    // Xiaohongshu is SPA-like; explicit DOM checks below decide success.
  }
}

async function extractPageState(tab) {
  return await tab.playwright.evaluate(() => {
    const body = document.body?.innerText || "";
    return {
      url: location.href,
      title: document.title || "",
      security_prompt: /Security Verification|安全验证|验证码|访问过于频繁|请求过于频繁|Request too frequent|安全限制|url is invalid|300017/i.test(body + " " + location.href + " " + document.title),
      login_prompt: /登录后|请先登录|登录即可/i.test(body),
      body_excerpt: body.slice(0, 1200),
      parent_comment_count: document.querySelectorAll('.parent-comment,[id^="comment-"]').length,
      scroller_found: Boolean(document.querySelector(".note-scroller")),
    };
  }, undefined, { timeoutMs: 20000 });
}

async function expandReplyButtons(tab, rounds, delayMs) {
  let clicks = 0;
  for (let i = 0; i < rounds; i += 1) {
    const clicked = await tab.playwright.evaluate(() => {
      const patterns = /(展开|更多|回复|条回复|view|more|reply)/i;
      const buttons = [...document.querySelectorAll('button, [role="button"], .reply, .show-more, .more')]
        .filter((el) => {
          const text = (el.innerText || el.textContent || el.getAttribute("aria-label") || "").trim();
          if (!text || !patterns.test(text)) return false;
          const rect = el.getBoundingClientRect();
          return rect.width > 0 && rect.height > 0;
        });
      const target = buttons[0];
      if (!target) return 0;
      target.click();
      return 1;
    }, undefined, { timeoutMs: 15000 }).catch(() => 0);
    if (!clicked) break;
    clicks += clicked;
    await sleep(delayMs);
  }
  return clicks;
}

async function scrollComments(tab, maxScrollRounds, scrollDelayMs) {
  const snapshots = [];
  let stableRounds = 0;
  let previousCount = -1;
  for (let i = 0; i < maxScrollRounds; i += 1) {
    const state = await tab.playwright.evaluate(() => {
      const scroller = document.querySelector(".note-scroller") || document.scrollingElement || document.documentElement;
      const before = document.querySelectorAll('.parent-comment,[id^="comment-"]').length;
      scroller.scrollBy({ top: Math.max(500, Math.floor(scroller.clientHeight * 0.85)), behavior: "instant" });
      return {
        before,
        scroll_top: scroller.scrollTop,
        scroll_height: scroller.scrollHeight,
        client_height: scroller.clientHeight,
        at_end: scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 8,
      };
    }, undefined, { timeoutMs: 15000 });
    await sleep(scrollDelayMs);
    const after = await tab.playwright.evaluate(() => document.querySelectorAll('.parent-comment,[id^="comment-"]').length, undefined, { timeoutMs: 15000 }).catch(() => state.before);
    snapshots.push({ round: i + 1, before: state.before, after, at_end: state.at_end });
    if (after <= previousCount) stableRounds += 1;
    else stableRounds = 0;
    previousCount = after;
    if (state.at_end && stableRounds >= 2) break;
  }
  return snapshots;
}

async function extractComments(tab, noteId) {
  return await tab.playwright.evaluate((targetNoteId) => {
    const clean = (value) => String(value || "").replace(/\s+/g, " ").trim();
    const blocks = [...document.querySelectorAll('.parent-comment,[id^="comment-"]')];
    const seen = new Set();
    const comments = [];
    for (const block of blocks) {
      const id = block.id || block.getAttribute("data-id") || block.getAttribute("data-comment-id") || "";
      const text = clean(block.innerText || "");
      if (!text || seen.has(id || text)) continue;
      seen.add(id || text);
      const nickname =
        clean(block.querySelector('[class*="author"],[class*="name"],[class*="user"]')?.innerText)
        || text.split(" ")[0]
        || "";
      const likeText =
        clean(block.querySelector('[class*="like"],[class*="count"]')?.innerText)
        || "";
      const parent = block.closest('.parent-comment') === block ? null : block.closest('.parent-comment')?.id || null;
      comments.push({
        comment_id: id || `dom-${comments.length + 1}`,
        parent_comment_id: parent,
        level: parent ? 2 : 1,
        note_id: targetNoteId,
        nickname,
        content: text,
        like_text: likeText,
        source: "chrome_dom",
      });
    }
    return {
      page_url: location.href,
      page_title: document.title || "",
      comments,
    };
  }, noteId, { timeoutMs: 30000 });
}

async function fetchOneNoteCommentsWithChrome({ tab, note, outputDir, maxScrollRounds = 28, maxReplyRounds = 14, scrollDelayMs = 3500, replyDelayMs = 900 }) {
  if (!tab) throw new Error("tab is required");
  const rawUrl = noteUrlOf(note);
  const noteId = noteIdOf(rawUrl) || noteIdOf(note);
  if (!noteId) throw new Error("note id is required");
  await tab.goto(rawUrl);
  await safeWaitForLoad(tab);
  await tab.playwright.waitForTimeout(4500);
  const initialState = await extractPageState(tab);
  let finalPath = "";
  try {
    finalPath = new URL(initialState.url || "").pathname;
  } catch {
    finalPath = "";
  }
  if (!finalPath.includes(noteId)) {
    throw new Error(`Xiaohongshu note navigation did not stay on target note ${noteId}; final URL was ${sanitizeUrl(initialState.url)}`);
  }
  if (initialState.security_prompt) {
    throw new Error("Xiaohongshu page shows Security Verification or request-frequency protection");
  }
  const scrollSnapshots = await scrollComments(tab, maxScrollRounds, scrollDelayMs);
  const replyClicks = await expandReplyButtons(tab, maxReplyRounds, replyDelayMs);
  const finalScrollSnapshots = replyClicks ? await scrollComments(tab, Math.min(6, maxScrollRounds), scrollDelayMs) : [];
  const extracted = await extractComments(tab, noteId);
  const comments = extracted.comments || [];
  const topLevel = comments.filter((row) => row.level === 1).length;
  const replies = comments.filter((row) => row.level === 2).length;
  const dir = path.resolve(outputDir || path.join("downloads", "xiaohongshu-comments-chrome", noteId));
  await mkdir(dir, { recursive: true });
  const jsonPath = path.join(dir, "comments.json");
  const fullPath = path.join(dir, "comments-full.json");
  const compact = comments.map((row) => ({
    comment_id: row.comment_id,
    parent_comment_id: row.parent_comment_id,
    level: row.level,
    note_id: row.note_id,
    nickname: row.nickname,
    content: row.content,
    like_text: row.like_text,
    source: row.source,
  }));
  const full = {
    note_id: noteId,
    note_url: sanitizeUrl(extracted.page_url || rawUrl),
    source: "chrome_plugin_dom_scroll",
    generated_at: nowIso(),
    meta: {
      initial_state: {
        url: sanitizeUrl(initialState.url),
        title: initialState.title,
        login_prompt: initialState.login_prompt,
        scroller_found: initialState.scroller_found,
      },
      scroll_rounds: scrollSnapshots.length + finalScrollSnapshots.length,
      reply_clicks: replyClicks,
      top_level_comments: topLevel,
      reply_comments: replies,
      total_comments: comments.length,
      limitation: "DOM-visible extraction only; no signed Xiaohongshu comment API replay.",
    },
    scroll_snapshots: [...scrollSnapshots, ...finalScrollSnapshots],
    comments,
  };
  await writeFile(jsonPath, `${JSON.stringify(compact, null, 2)}\n`, "utf8");
  await writeFile(fullPath, `${JSON.stringify(full, null, 2)}\n`, "utf8");
  return {
    outputDir: dir,
    jsonPath,
    fullPath,
    summary: {
      note_id: noteId,
      total_comments: comments.length,
      top_level_comments: topLevel,
      reply_comments: replies,
      reply_clicks: replyClicks,
      source: "chrome_plugin_dom_scroll",
    },
  };
}

export async function collectXiaohongshuCommentsWithChrome({ tab, notes, outputDir, maxScrollRounds = 28, maxReplyRounds = 14, scrollDelayMs = 3500, replyDelayMs = 900 }) {
  if (!tab) throw new Error("tab is required");
  const list = Array.isArray(notes) ? notes : [notes].filter(Boolean);
  if (!list.length) throw new Error("notes must be a non-empty array or value");
  const root = path.resolve(outputDir || path.join("downloads", "xiaohongshu-comments-chrome"));
  await mkdir(root, { recursive: true });
  const results = [];
  const failures = [];
  for (const item of list) {
    try {
      const noteId = noteIdOf(noteUrlOf(item)) || noteIdOf(item);
      results.push(await fetchOneNoteCommentsWithChrome({
        tab,
        note: item,
        outputDir: path.join(root, noteId || `note-${results.length + failures.length + 1}`),
        maxScrollRounds,
        maxReplyRounds,
        scrollDelayMs,
        replyDelayMs,
      }));
    } catch (error) {
      failures.push({ note: typeof item === "object" ? sanitizeUrl(item.note_url || item.url || "") : sanitizeUrl(item), error: String(error?.message || error).slice(-3000), time: nowIso() });
    }
  }
  const manifest = {
    platform: "xiaohongshu",
    source: "chrome_plugin_dom_scroll",
    generated_at: nowIso(),
    output_dir: root,
    results: results.map((item) => item.summary),
    failures,
    summary: {
      notes: list.length,
      processed: results.length,
      failed: failures.length,
      total_comments: results.reduce((sum, item) => sum + (item.summary.total_comments || 0), 0),
    },
  };
  const manifestPath = path.join(root, "xiaohongshu-comments-chrome-manifest.json");
  await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  return { outputDir: root, manifestPath, manifest, results, failures };
}

export { fetchOneNoteCommentsWithChrome, noteIdOf, sanitizeUrl };
