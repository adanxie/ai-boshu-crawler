import crypto from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const BVID_RE = /(BV[0-9A-Za-z]{10})/;
const mixinKeyEncTab = [
  46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
  27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
  37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
  22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
];

function nowIso() {
  return new Date().toISOString();
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function extractVideoId(input) {
  const text = typeof input === "object"
    ? String(input.bvid || input.platform_video_id || input.url || input.video || "")
    : String(input || "");
  const bvid = text.match(BVID_RE)?.[1];
  if (bvid) return { type: "bvid", value: bvid };
  const aid = text.match(/\bav?(\d{5,})\b/i)?.[1] || text.match(/\baid=(\d{5,})\b/i)?.[1];
  if (aid) return { type: "aid", value: aid };
  throw new Error(`Could not extract Bilibili BV/aid from ${text.slice(0, 120)}`);
}

function videoPageUrl(videoId) {
  return videoId.type === "bvid"
    ? `https://www.bilibili.com/video/${videoId.value}/`
    : `https://www.bilibili.com/video/av${videoId.value}/`;
}

function getMixinKey(imgKey, subKey) {
  const raw = `${imgKey}${subKey}`;
  return mixinKeyEncTab.map((n) => raw[n]).join("").slice(0, 32);
}

function fileKey(url) {
  const name = String(url || "").split("/").pop() || "";
  return name.split(".")[0];
}

function signParams(params, wbi) {
  const signed = { ...params, wts: Math.floor(Date.now() / 1000) };
  const keys = Object.keys(signed).sort();
  const query = keys.map((key) => {
    const value = String(signed[key]).replace(/[!'()*]/g, "");
    return `${encodeURIComponent(key)}=${encodeURIComponent(value)}`;
  }).join("&");
  const wRid = crypto.createHash("md5").update(query + wbi.mixinKey).digest("hex");
  return `${query}&w_rid=${wRid}`;
}

function normalizeComment(comment, video, level) {
  const member = comment.member || {};
  const content = comment.content || {};
  const root = String(comment.root && comment.root !== 0 ? comment.root : comment.rpid);
  return {
    comment_id: String(comment.rpid),
    parent_comment_id: String(comment.parent || 0),
    root_comment_id: level === 1 ? String(comment.rpid) : root,
    level,
    create_time: comment.ctime,
    video_id: String(video.aid),
    bvid: video.bvid || "",
    content: content.message || "",
    user_id: String(member.mid || ""),
    nickname: member.uname || "",
    sex: member.sex || "",
    sign: member.sign || "",
    avatar: member.avatar || "",
    sub_comment_count: String(comment.rcount || 0),
    like_count: comment.like || 0,
    last_modify_ts: Date.now(),
  };
}

async function safeWaitForLoad(tab, timeoutMs = 30000) {
  try {
    await tab.playwright.waitForLoadState({ state: "domcontentloaded", timeoutMs });
  } catch {
    // Bilibili pages keep streaming resources; API calls below verify page context.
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

async function browserFetchJson(cdp, url) {
  const result = await evalInPage(cdp, async (targetUrl) => {
    const res = await fetch(targetUrl, {
      credentials: "include",
      headers: { accept: "application/json, text/plain, */*" },
    });
    const text = await res.text();
    let json;
    try {
      json = JSON.parse(text);
    } catch {
      return { ok: res.ok, status: res.status, text: text.slice(0, 500) };
    }
    return { ok: res.ok, status: res.status, json };
  }, [url], 45000);
  if (!result?.ok) {
    const error = new Error(`HTTP ${result?.status || "unknown"} for Bilibili API`);
    error.status = result?.status;
    throw error;
  }
  if (!result.json || result.json.code !== 0) {
    const error = new Error(`Bilibili API error: ${JSON.stringify(result.json).slice(0, 800)}`);
    error.code = result.json?.code;
    throw error;
  }
  return result.json.data;
}

async function signedGet(cdp, uri, params, wbi, options) {
  for (let attempt = 0; ; attempt += 1) {
    const query = signParams(params, wbi);
    try {
      return await browserFetchJson(cdp, `https://api.bilibili.com${uri}?${query}`);
    } catch (error) {
      const retryable = [412, 429, 500, 502, 503, 504].includes(Number(error.status || error.code));
      if (!retryable || attempt >= options.apiRetries) throw error;
      await sleep(options.retryDelayMs * (attempt + 1));
    }
  }
}

async function fetchOneVideoWithChrome({ tab, video, outputDir, maxRoot = 30, includeReplies = false, delayMs = 500, replyDelayMs = 300, apiRetries = 1, retryDelayMs = 60000 }) {
  if (!tab) throw new Error("tab is required");
  const videoId = extractVideoId(video);
  const startedAt = nowIso();
  await tab.goto(videoPageUrl(videoId));
  await safeWaitForLoad(tab);
  await tab.playwright.waitForTimeout(2500);

  const cdp = await tab.capabilities.get("cdp");
  await cdp.send("Runtime.enable", {}, { timeoutMs: 10000 });

  const viewParams = videoId.type === "bvid"
    ? `bvid=${encodeURIComponent(videoId.value)}`
    : `aid=${encodeURIComponent(videoId.value)}`;
  const view = await browserFetchJson(cdp, `https://api.bilibili.com/x/web-interface/view?${viewParams}`);
  const resolvedVideo = {
    aid: view.aid,
    bvid: view.bvid,
    title: view.title,
    stat_reply: view.stat?.reply,
  };
  const nav = await browserFetchJson(cdp, "https://api.bilibili.com/x/web-interface/nav");
  const imgKey = fileKey(nav.wbi_img?.img_url);
  const subKey = fileKey(nav.wbi_img?.sub_url);
  if (!imgKey || !subKey) throw new Error("Cannot read Bilibili WBI keys from nav response");
  const wbi = { mixinKey: getMixinKey(imgKey, subKey) };
  const options = { apiRetries, retryDelayMs, delayMs, replyDelayMs };

  const rows = [];
  const seen = new Set();
  const rootsForReplies = [];
  const stats = {
    video: typeof video === "object" ? video.url || video.video || resolvedVideo.bvid : String(video),
    bvid: resolvedVideo.bvid || "",
    aid: String(resolvedVideo.aid || ""),
    title: resolvedVideo.title || "",
    login: Boolean(nav.isLogin),
    root_comments: 0,
    reply_comments: 0,
    total_rows: 0,
    duplicate_skips: 0,
    roots_with_replies: 0,
    declared_reply_count: 0,
    started_at: startedAt,
    source: "chrome_plugin",
  };

  let next = 0;
  while (true) {
    const data = await signedGet(cdp, "/x/v2/reply/wbi/main", {
      oid: resolvedVideo.aid,
      type: 1,
      mode: 3,
      ps: 20,
      next,
    }, wbi, options);

    let replies = Array.isArray(data.replies) ? data.replies : [];
    if (maxRoot && stats.root_comments + replies.length > maxRoot) {
      replies = replies.slice(0, maxRoot - stats.root_comments);
    }
    for (const comment of replies) {
      const id = String(comment.rpid);
      if (seen.has(id)) {
        stats.duplicate_skips += 1;
        continue;
      }
      seen.add(id);
      rows.push(normalizeComment(comment, resolvedVideo, 1));
      stats.root_comments += 1;
      stats.total_rows += 1;
      const rcount = Number(comment.rcount || 0);
      if (includeReplies && rcount > 0) {
        rootsForReplies.push({ rpid: comment.rpid, rcount });
        stats.roots_with_replies += 1;
        stats.declared_reply_count += rcount;
      }
    }
    if (data.cursor?.is_end || replies.length === 0 || (maxRoot && stats.root_comments >= maxRoot)) break;
    next = data.cursor?.next;
    if (next === undefined || next === null) break;
    await sleep(delayMs);
  }

  if (includeReplies) {
    for (const root of rootsForReplies) {
      let pn = 1;
      while (true) {
        const data = await signedGet(cdp, "/x/v2/reply/reply", {
          oid: resolvedVideo.aid,
          type: 1,
          mode: 3,
          ps: 20,
          pn,
          root: root.rpid,
        }, wbi, options);
        const list = Array.isArray(data.replies) ? data.replies : [];
        for (const comment of list) {
          const id = String(comment.rpid);
          if (seen.has(id)) {
            stats.duplicate_skips += 1;
            continue;
          }
          seen.add(id);
          rows.push(normalizeComment(comment, resolvedVideo, 2));
          stats.reply_comments += 1;
          stats.total_rows += 1;
        }
        const count = Number(data.page?.count || 0);
        if (list.length === 0 || count <= pn * 20) break;
        pn += 1;
        await sleep(replyDelayMs);
      }
      await sleep(replyDelayMs);
    }
  }

  stats.finished_at = nowIso();
  const dir = path.resolve(outputDir || path.join("downloads", "comments", stats.bvid || stats.aid));
  await mkdir(dir, { recursive: true });
  const jsonlPath = path.join(dir, "comments.jsonl");
  const jsonPath = path.join(dir, "comments.json");
  const manifestPath = path.join(dir, "comments-manifest.json");
  await writeFile(jsonlPath, `${rows.map((row) => JSON.stringify(row)).join("\n")}${rows.length ? "\n" : ""}`, "utf8");
  await writeFile(jsonPath, `${JSON.stringify({ stats, comments: rows }, null, 2)}\n`, "utf8");
  await writeFile(manifestPath, `${JSON.stringify({ ...stats, output: jsonlPath, json: jsonPath }, null, 2)}\n`, "utf8");
  return { outputDir: dir, jsonlPath, jsonPath, manifestPath, stats };
}

export async function collectBiliCommentsWithChrome({ tab, videos, outputDir, maxRoot = 30, includeReplies = false, delayMs = 500, replyDelayMs = 300, apiRetries = 1, retryDelayMs = 60000 }) {
  if (!tab) throw new Error("tab is required");
  const list = Array.isArray(videos) ? videos : [videos].filter(Boolean);
  if (!list.length) throw new Error("videos must be a non-empty array or value");
  const root = path.resolve(outputDir || path.join("downloads", "comments-chrome"));
  await mkdir(root, { recursive: true });
  const results = [];
  const failures = [];
  for (const item of list) {
    try {
      const videoId = extractVideoId(item);
      const result = await fetchOneVideoWithChrome({
        tab,
        video: item,
        outputDir: path.join(root, videoId.value),
        maxRoot,
        includeReplies,
        delayMs,
        replyDelayMs,
        apiRetries,
        retryDelayMs,
      });
      results.push(result);
    } catch (error) {
      failures.push({ video: item, error: String(error?.message || error).slice(-3000), time: nowIso() });
    }
  }
  const manifest = {
    platform: "bili",
    source: "chrome_plugin",
    generated_at: nowIso(),
    output_dir: root,
    results: results.map((item) => item.stats),
    failures,
    summary: {
      videos: list.length,
      processed: results.length,
      failed: failures.length,
      total_rows: results.reduce((sum, item) => sum + (item.stats.total_rows || 0), 0),
    },
  };
  const manifestPath = path.join(root, "bilibili-comments-chrome-manifest.json");
  await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  return { outputDir: root, manifestPath, manifest, results, failures };
}

export { fetchOneVideoWithChrome, extractVideoId };
