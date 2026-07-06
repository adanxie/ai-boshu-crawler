import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const AWEME_ID_RE = /\b\d{16,22}\b/;

function nowIso() {
  return new Date().toISOString();
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function extractAwemeId(input) {
  const text = typeof input === "object"
    ? String(input.aweme_id || input.platform_video_id || input.url || input.video_url || "")
    : String(input || "");
  try {
    const url = new URL(text);
    for (const key of ["modal_id", "aweme_id", "item_id"]) {
      const value = url.searchParams.get(key);
      if (value && AWEME_ID_RE.test(value)) return value.match(AWEME_ID_RE)[0];
    }
    const match = url.pathname.match(/\/(?:video|share\/video)\/(\d{16,22})/);
    if (match) return match[1];
  } catch {
    // Fall through.
  }
  const match = text.match(AWEME_ID_RE);
  if (match) return match[0];
  throw new Error(`Could not extract Douyin aweme_id from ${text.slice(0, 120)}`);
}

function videoUrlOf(input) {
  if (typeof input === "object" && (input.video_url || input.url)) return String(input.video_url || input.url);
  return `https://www.douyin.com/video/${extractAwemeId(input)}`;
}

async function safeWaitForLoad(tab, timeoutMs = 30000) {
  try {
    await tab.playwright.waitForLoadState({ state: "domcontentloaded", timeoutMs });
  } catch {
    // Douyin is a long-lived SPA; page-state checks below decide success.
  }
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

async function evalInPage(cdp, fn, args = [], timeoutMs = 30000) {
  return await readRuntimeValue(cdp, `(${fn.toString()})(...${JSON.stringify(args)})`, timeoutMs);
}

function normalizeRoot(row, awemeId) {
  return {
    comment_id: row.cid ? String(row.cid) : "",
    text: row.text || "",
    user_name: row.user?.nickname || "",
    user_id: row.user?.uid ? String(row.user.uid) : "",
    sec_uid: row.user?.sec_uid || "",
    unique_id: row.user?.unique_id || "",
    like_count: row.digg_count || 0,
    reply_count: row.reply_comment_total || row.reply_comment_count || 0,
    create_time: row.create_time || null,
    ip_label: row.ip_label || row.ip_label_text || "",
    parent_id: null,
    aweme_id: awemeId,
    level: 1,
    raw: row,
  };
}

function normalizeReply(row, awemeId, parentId) {
  return {
    comment_id: row.cid ? String(row.cid) : "",
    text: row.text || "",
    user_name: row.user?.nickname || "",
    user_id: row.user?.uid ? String(row.user.uid) : "",
    sec_uid: row.user?.sec_uid || "",
    unique_id: row.user?.unique_id || "",
    like_count: row.digg_count || 0,
    reply_count: 0,
    create_time: row.create_time || null,
    ip_label: row.ip_label || row.ip_label_text || "",
    parent_id: parentId ? String(parentId) : null,
    aweme_id: awemeId,
    level: 2,
    raw: row,
  };
}

async function fetchRootComments(cdp, { awemeId, maxPages, pageSize, delayMs, requestTimeoutMs }) {
  const json = await evalInPage(cdp, async (opts) => {
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const withTimeout = (promise, ms) => Promise.race([
      promise,
      new Promise((_, reject) => setTimeout(() => reject(new Error("timeout")), ms)),
    ]);
    const signUrl = (url) => {
      if (window.byted_acrawler?.frontierSign) {
        const signed = window.byted_acrawler.frontierSign(url.pathname + url.search);
        if (signed && signed["X-Bogus"]) url.searchParams.set("X-Bogus", signed["X-Bogus"]);
      }
      return url;
    };
    const bodyText = document.body?.innerText || "";
    const pageState = {
      title: document.title || "",
      url: location.href,
      login_prompt: /登录后|请先登录|登录即可|验证码|验证/i.test(bodyText),
      security_prompt: /验证码|安全验证|环境异常|访问过于频繁|请求过于频繁|滑块/i.test(bodyText),
      body_excerpt: bodyText.slice(0, 1000),
      has_frontier_sign: Boolean(window.byted_acrawler?.frontierSign),
    };
    if (pageState.security_prompt) {
      return JSON.stringify({ ok: false, stage: "page_state", page_state: pageState, comments: [] });
    }
    const base = performance.getEntriesByType("resource")
      .map((entry) => entry.name)
      .find((url) => url.includes("/comment/list/") && !url.includes("/comment/list/reply/") && url.includes(`aweme_id=${opts.awemeId}`)) || "";
    const roots = [];
    const seen = new Set();
    let duplicates = 0;
    let cursor = 0;
    let hasMore = 1;
    let reportedTotal = null;
    let pages = 0;
    while (hasMore && pages < opts.maxPages) {
      const url = base ? new URL(base) : new URL("https://www.douyin.com/aweme/v1/web/comment/list/");
      url.searchParams.delete("X-Bogus");
      if (!base) {
        for (const [key, value] of Object.entries({
          device_platform: "webapp",
          aid: "6383",
          channel: "channel_pc_web",
          aweme_id: opts.awemeId,
          item_type: "0",
        })) url.searchParams.set(key, value);
      }
      url.searchParams.set("aweme_id", opts.awemeId);
      url.searchParams.set("cursor", String(cursor));
      url.searchParams.set("count", String(opts.pageSize));
      signUrl(url);
      const payload = await withTimeout(fetch(url.toString(), {
        credentials: "include",
        headers: { accept: "application/json, text/plain, */*" },
      }).then(async (response) => {
        const text = await response.text();
        try {
          return JSON.parse(text);
        } catch {
          return { status_code: -1, status_msg: "json_parse_failed", body_excerpt: text.slice(0, 500) };
        }
      }), opts.requestTimeoutMs);
      if (payload.status_code !== undefined && payload.status_code !== 0) {
        return JSON.stringify({ ok: false, stage: "root_api", payload, page_state: pageState, comments: roots, reported_total: reportedTotal, pages, cursor, has_more: hasMore });
      }
      reportedTotal = payload.total ?? reportedTotal;
      for (const comment of (payload.comments || [])) {
        const cid = comment.cid ? String(comment.cid) : "";
        if (cid && seen.has(cid)) {
          duplicates += 1;
          continue;
        }
        if (cid) seen.add(cid);
        roots.push(comment);
      }
      cursor = payload.cursor;
      hasMore = payload.has_more ? 1 : 0;
      pages += 1;
      if (!(payload.comments || []).length) break;
      await sleep(opts.delayMs);
    }
    return JSON.stringify({
      ok: true,
      aweme_id: opts.awemeId,
      reported_total: reportedTotal,
      fetched_root_comments: roots.length,
      duplicate_roots_removed: duplicates,
      root_pages: pages,
      has_more: hasMore,
      cursor,
      page_state: pageState,
      comments: roots,
    });
  }, [{ awemeId, maxPages, pageSize, delayMs, requestTimeoutMs }], requestTimeoutMs * Math.max(2, maxPages + 1));
  return JSON.parse(json);
}

async function fetchReplies(cdp, { awemeId, roots, pageSize, delayMs, requestTimeoutMs, replyMaxPages = 10 }) {
  const replies = [];
  const errors = [];
  for (const root of roots) {
    const parentId = root.cid ? String(root.cid) : "";
    const declared = Number(root.reply_comment_total || root.reply_comment_count || 0);
    const inline = Array.isArray(root.reply_comment) ? root.reply_comment : [];
    for (const item of inline) replies.push({ row: item, parentId });
    if (!parentId || declared <= inline.length) continue;
    const json = await evalInPage(cdp, async (opts) => {
      const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
      const withTimeout = (promise, ms) => Promise.race([
        promise,
        new Promise((_, reject) => setTimeout(() => reject(new Error("timeout")), ms)),
      ]);
      const signUrl = (url) => {
        const signed = window.byted_acrawler?.frontierSign
          ? window.byted_acrawler.frontierSign(url.pathname + url.search)
          : null;
        if (signed && signed["X-Bogus"]) url.searchParams.set("X-Bogus", signed["X-Bogus"]);
        return url;
      };
      const replies = [];
      const errors = [];
      let cursor = 0;
      let hasMore = 1;
      let pages = 0;
      while (hasMore && pages < opts.replyMaxPages) {
        const url = new URL("https://www.douyin.com/aweme/v1/web/comment/list/reply/");
        for (const [key, value] of Object.entries({
          device_platform: "webapp",
          aid: "6383",
          channel: "channel_pc_web",
          item_id: opts.awemeId,
          comment_id: opts.parentId,
          cursor: String(cursor),
          count: String(opts.pageSize),
        })) url.searchParams.set(key, value);
        signUrl(url);
        try {
          const payload = await withTimeout(fetch(url.toString(), {
            credentials: "include",
            headers: { accept: "application/json, text/plain, */*" },
          }).then(async (response) => {
            const text = await response.text();
            try {
              return JSON.parse(text);
            } catch {
              return { status_code: -1, status_msg: "json_parse_failed", body_excerpt: text.slice(0, 500) };
            }
          }), opts.requestTimeoutMs);
          if (payload.status_code !== undefined && payload.status_code !== 0) {
            errors.push({ parent_id: opts.parentId, status_code: payload.status_code, status_msg: payload.status_msg || payload.message || "", body_excerpt: payload.body_excerpt || "" });
            break;
          }
          replies.push(...(payload.comments || []));
          cursor = payload.cursor;
          hasMore = payload.has_more ? 1 : 0;
          pages += 1;
          if (!(payload.comments || []).length) break;
          await sleep(opts.delayMs);
        } catch (error) {
          errors.push({ parent_id: opts.parentId, error: String(error?.message || error) });
          break;
        }
      }
      return JSON.stringify({ parent_id: opts.parentId, replies, errors, pages });
    }, [{ awemeId, parentId, pageSize, delayMs, requestTimeoutMs, replyMaxPages }], requestTimeoutMs * Math.max(2, replyMaxPages + 1));
    const data = JSON.parse(json);
    for (const item of data.replies || []) replies.push({ row: item, parentId });
    errors.push(...(data.errors || []));
    await sleep(delayMs);
  }
  return { replies, errors };
}

async function fetchOneVideoWithChrome({ tab, video, outputDir, maxPages = 1, pageSize = 20, includeReplies = false, delayMs = 1500, requestTimeoutMs = 45000, replyMaxPages = 10 }) {
  if (!tab) throw new Error("tab is required");
  const awemeId = extractAwemeId(video);
  const videoUrl = videoUrlOf(video);
  await tab.goto("https://www.douyin.com");
  await safeWaitForLoad(tab);
  await tab.playwright.waitForTimeout(1800);
  await tab.goto(videoUrl);
  await safeWaitForLoad(tab);
  await tab.playwright.waitForTimeout(6500);

  const cdp = await tab.capabilities.get("cdp");
  await cdp.send("Runtime.enable", {}, { timeoutMs: 10000 });
  const rootData = await fetchRootComments(cdp, { awemeId, maxPages, pageSize, delayMs, requestTimeoutMs });
  if (!rootData.ok) {
    throw new Error(`Douyin root comment fetch failed: ${JSON.stringify(rootData).slice(0, 1200)}`);
  }

  const roots = rootData.comments || [];
  let replyBundle = { replies: [], errors: [] };
  if (includeReplies) {
    replyBundle = await fetchReplies(cdp, { awemeId, roots, pageSize, delayMs, requestTimeoutMs, replyMaxPages });
  } else {
    for (const root of roots) {
      const parentId = root.cid ? String(root.cid) : "";
      for (const item of (Array.isArray(root.reply_comment) ? root.reply_comment : [])) {
        replyBundle.replies.push({ row: item, parentId });
      }
    }
  }

  const comments = [];
  const seen = new Set();
  for (const root of roots) {
    const row = normalizeRoot(root, awemeId);
    if (row.comment_id && seen.has(row.comment_id)) continue;
    if (row.comment_id) seen.add(row.comment_id);
    comments.push(row);
  }
  let duplicateReplies = 0;
  for (const item of replyBundle.replies) {
    const row = normalizeReply(item.row, awemeId, item.parentId);
    if (row.comment_id && seen.has(row.comment_id)) {
      duplicateReplies += 1;
      continue;
    }
    if (row.comment_id) seen.add(row.comment_id);
    comments.push(row);
  }

  const dir = path.resolve(outputDir || path.join("downloads", "douyin-comments-chrome", awemeId));
  await mkdir(dir, { recursive: true });
  const jsonlPath = path.join(dir, "comments-all.jsonl");
  const jsonPath = path.join(dir, "comments-all.json");
  const metadataPath = path.join(dir, "metadata.json");
  const all = {
    aweme_id: awemeId,
    video_url: `https://www.douyin.com/video/${awemeId}`,
    source: "chrome_plugin: /comment/list/ plus optional signed /comment/list/reply/",
    reported_total: rootData.reported_total,
    root_count: comments.filter((row) => row.level === 1).length,
    root_pages: rootData.root_pages,
    root_duplicates_removed: rootData.duplicate_roots_removed,
    reply_count: comments.filter((row) => row.level === 2).length,
    reply_duplicates_removed: duplicateReplies,
    reply_errors: replyBundle.errors,
    total_saved: comments.length,
    page_state: rootData.page_state,
    comments,
  };
  const metadata = {
    aweme_id: awemeId,
    output_dir: dir,
    started_source: "chrome_plugin",
    generated_at: nowIso(),
    comments: {
      reported_total: all.reported_total,
      root_count: all.root_count,
      reply_count: all.reply_count,
      total_saved: all.total_saved,
      reply_errors: all.reply_errors.length,
    },
    output_paths: { jsonl: jsonlPath, json: jsonPath },
  };
  await writeFile(jsonlPath, `${comments.map((row) => JSON.stringify(row)).join("\n")}${comments.length ? "\n" : ""}`, "utf8");
  await writeFile(jsonPath, `${JSON.stringify(all, null, 2)}\n`, "utf8");
  await writeFile(metadataPath, `${JSON.stringify(metadata, null, 2)}\n`, "utf8");
  return { outputDir: dir, jsonlPath, jsonPath, metadataPath, metadata, all };
}

export async function collectDouyinCommentsWithChrome({ tab, videos, outputDir, maxPages = 1, pageSize = 20, includeReplies = false, delayMs = 1500, requestTimeoutMs = 45000, replyMaxPages = 10 }) {
  if (!tab) throw new Error("tab is required");
  const list = Array.isArray(videos) ? videos : [videos].filter(Boolean);
  if (!list.length) throw new Error("videos must be a non-empty array or value");
  const root = path.resolve(outputDir || path.join("downloads", "douyin-comments-chrome"));
  await mkdir(root, { recursive: true });
  const results = [];
  const failures = [];
  for (const item of list) {
    try {
      const awemeId = extractAwemeId(item);
      results.push(await fetchOneVideoWithChrome({
        tab,
        video: item,
        outputDir: path.join(root, awemeId),
        maxPages,
        pageSize,
        includeReplies,
        delayMs,
        requestTimeoutMs,
        replyMaxPages,
      }));
    } catch (error) {
      failures.push({ video: item, error: String(error?.message || error).slice(-3000), time: nowIso() });
    }
  }
  const manifest = {
    platform: "douyin",
    source: "chrome_plugin",
    generated_at: nowIso(),
    output_dir: root,
    results: results.map((item) => item.metadata),
    failures,
    summary: {
      videos: list.length,
      processed: results.length,
      failed: failures.length,
      total_saved: results.reduce((sum, item) => sum + (item.metadata.comments.total_saved || 0), 0),
    },
  };
  const manifestPath = path.join(root, "douyin-comments-chrome-manifest.json");
  await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  return { outputDir: root, manifestPath, manifest, results, failures };
}

export { fetchOneVideoWithChrome, extractAwemeId };
