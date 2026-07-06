#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import process from 'node:process';

function findOpencli() {
  if (process.env.OPENCLI_JS) return { command: process.execPath, prefix: [process.env.OPENCLI_JS] };
  if (process.platform !== 'win32') return { command: process.env.OPENCLI_BIN || 'opencli', prefix: [] };

  const pathEntries = (process.env.PATH || '').split(path.delimiter).filter(Boolean);
  for (const dir of pathEntries) {
    const entry = path.join(dir, 'node_modules', '@jackwener', 'opencli', 'dist', 'src', 'main.js');
    if (fs.existsSync(entry)) return { command: process.execPath, prefix: [entry] };
  }

  const appData = process.env.APPDATA ? path.join(process.env.APPDATA, 'npm', 'node_modules', '@jackwener', 'opencli', 'dist', 'src', 'main.js') : null;
  if (appData && fs.existsSync(appData)) return { command: process.execPath, prefix: [appData] };
  throw new Error('Unable to locate OpenCLI entrypoint. Set OPENCLI_JS to @jackwener/opencli/dist/src/main.js.');
}

const OPENCLI = findOpencli();

function redactArg(value) {
  return String(value).replace(/xsec_token=[^&\s]+/g, 'xsec_token=<redacted>');
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function parseNonNegativeInt(value, name) {
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) throw new Error(`${name} must be a non-negative number`);
  return Math.floor(n);
}

function usage() {
  console.log(`Usage: node download-video-comments.mjs <signed-note-url> [options]

Options:
  --output <dir>     Output root. Default: .tmp/xhs-download
  --session <name>   OpenCLI browser session name
  --note-id <id>     Note id when it cannot be parsed from URL
  --cooldown-ms <n>       Wait between script starts. Default: 120000
  --scroll-delay-ms <n>   Delay after each comment scroll. Default: 3500
  --reply-delay-ms <n>    Delay after each reply click. Default: 900
  --image-delay-ms <n>    Delay between comment image downloads. Default: 1000
  --max-scroll-rounds <n> Max comment scroll rounds. Default: 28
  --max-reply-rounds <n>  Max reply expansion rounds. Default: 14
  --fetch-first-page-api  Extra API fetch for first-page fields. Default: false
  --no-images        Do not download comment pictures
  --keep-session     Do not close the browser session after export
  -h, --help         Show this help
`);
}

function parseArgs(argv) {
  const opts = {
    output: '.tmp/xhs-download',
    downloadImages: true,
    keepSession: false,
    cooldownMs: 120_000,
    scrollDelayMs: 3500,
    replyDelayMs: 900,
    imageDelayMs: 1000,
    maxScrollRounds: 28,
    maxReplyRounds: 14,
    fetchFirstPageApi: false,
  };
  const positional = [];
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--help' || arg === '-h') opts.help = true;
    else if (arg === '--output') opts.output = argv[++i];
    else if (arg === '--session') opts.session = argv[++i];
    else if (arg === '--note-id') opts.noteId = argv[++i];
    else if (arg === '--cooldown-ms') opts.cooldownMs = parseNonNegativeInt(argv[++i], '--cooldown-ms');
    else if (arg === '--scroll-delay-ms') opts.scrollDelayMs = parseNonNegativeInt(argv[++i], '--scroll-delay-ms');
    else if (arg === '--reply-delay-ms') opts.replyDelayMs = parseNonNegativeInt(argv[++i], '--reply-delay-ms');
    else if (arg === '--image-delay-ms') opts.imageDelayMs = parseNonNegativeInt(argv[++i], '--image-delay-ms');
    else if (arg === '--max-scroll-rounds') opts.maxScrollRounds = parseNonNegativeInt(argv[++i], '--max-scroll-rounds');
    else if (arg === '--max-reply-rounds') opts.maxReplyRounds = parseNonNegativeInt(argv[++i], '--max-reply-rounds');
    else if (arg === '--fetch-first-page-api') opts.fetchFirstPageApi = true;
    else if (arg === '--no-images') opts.downloadImages = false;
    else if (arg === '--keep-session') opts.keepSession = true;
    else positional.push(arg);
  }
  opts.noteUrl = positional[0];
  return opts;
}

function runBrowser(session, args, { json = false, allowFail = false } = {}) {
  const result = spawnSync(OPENCLI.command, [...OPENCLI.prefix, 'browser', session, ...args], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
    maxBuffer: 64 * 1024 * 1024,
  });
  if (result.error) throw result.error;
  if (result.status !== 0 && !allowFail) {
    throw new Error(`opencli browser ${session} ${args.map(redactArg).join(' ')} failed with exit code ${result.status}\n${result.stderr || ''}`);
  }
  if (json) return parseJson(result.stdout || '');
  return result.stdout || '';
}

function parseJson(stdout) {
  const text = stdout.trim();
  try {
    return JSON.parse(text);
  } catch {
    const firstArray = text.indexOf('[');
    const firstObject = text.indexOf('{');
    const starts = [firstArray, firstObject].filter((n) => n >= 0).sort((a, b) => a - b);
    for (const start of starts) {
      for (let end = text.length; end > start; end -= 1) {
        try {
          return JSON.parse(text.slice(start, end));
        } catch {
          // Try a shorter suffix.
        }
      }
    }
    throw new Error(`Unable to parse JSON from OpenCLI output: ${text.slice(0, 500)}`);
  }
}

function parseNoteId(noteUrl, explicit) {
  if (explicit) return explicit;
  const text = String(noteUrl || '');
  const profileNote = text.match(/\/user\/profile\/[0-9a-fA-F]+\/([0-9a-fA-F]+)/);
  if (profileNote) return profileNote[1];
  const match = text.match(/(?:\/explore\/|\/discovery\/item\/|\/search_result\/)([0-9a-fA-F]+)/)
    || text.match(/[?&]note_id=([0-9a-fA-F]+)/)
    || text.match(/^([0-9a-fA-F]{24})$/);
  return match?.[1];
}

function cachePath(session) {
  return path.join(os.homedir(), '.opencli', 'cache', 'browser-network', `${session}.json`);
}

function sanitizeUrl(value) {
  if (!value) return value;
  try {
    const url = new URL(value);
    url.search = '';
    url.hash = '';
    return url.toString();
  } catch {
    return String(value).split('?')[0];
  }
}

function sanitizeUser(user) {
  if (!user || typeof user !== 'object') return user;
  const cleaned = {};
  for (const [key, value] of Object.entries(user)) {
    if (/token/i.test(key)) continue;
    cleaned[key] = typeof value === 'string' && /^https?:\/\//i.test(value) ? sanitizeUrl(value) : value;
  }
  return cleaned;
}

function xsecTokenOf(noteUrl) {
  try {
    return new URL(noteUrl).searchParams.get('xsec_token');
  } catch {
    return null;
  }
}

function firstPageFetchScript(noteId, token) {
  const endpoint = `https://edith.xiaohongshu.com/api/sns/web/v2/comment/page?note_id=${encodeURIComponent(noteId)}&cursor=&top_comment_id=&image_formats=jpg,webp,avif&xsec_token=${encodeURIComponent(token)}`;
  return `(async () => {
    const response = await fetch(${JSON.stringify(endpoint)}, {
      credentials: 'include',
      headers: { accept: 'application/json, text/plain, */*' }
    });
    return await response.json();
  })()`;
}

function normalizeTime(msOrSec) {
  const n = Number(msOrSec);
  if (!Number.isFinite(n) || n <= 0) return null;
  const ms = n < 10_000_000_000 ? n * 1000 : n;
  return new Date(ms).toISOString();
}

function collectApiComments(cacheFile, extraEntries = []) {
  const entries = fs.existsSync(cacheFile) ? JSON.parse(fs.readFileSync(cacheFile, 'utf8')) : [];
  const map = new Map();
  const add = (raw, parentId = null) => {
    if (!raw?.id) return;
    const pictures = Array.isArray(raw.pictures)
      ? raw.pictures.map((pic) => ({
          file_id: pic.file_id || null,
          url: pic.url || pic.original || pic.url_default || null,
          width: pic.width || null,
          height: pic.height || null,
        })).filter((pic) => pic.url)
      : [];
    map.set(raw.id, {
      id: raw.id,
      parent_id: parentId || raw.target_comment?.id || raw.target_comment_id || null,
      text: raw.content || '',
      api_content: raw.content || '',
      likes: raw.like_count ?? null,
      ip_location: raw.ip_location || null,
      create_time: raw.create_time || null,
      create_time_iso: normalizeTime(raw.create_time),
      target_comment_id: raw.target_comment?.id || raw.target_comment_id || null,
      show_tags: raw.show_tags || [],
      user: sanitizeUser(raw.user_info || raw.user || {}),
      pictures,
    });
    for (const sub of raw.sub_comments || []) add(sub, raw.id);
  };

  const payloads = Array.isArray(entries)
    ? entries
    : Array.isArray(entries?.entries)
      ? entries.entries
      : Object.values(entries || {});
  for (const entry of [...extraEntries, ...payloads]) {
    const url = entry.url || entry.request?.url || '';
    if (!url.includes('/api/sns/web/v2/comment/')) continue;
    let body = entry.body || entry.response?.body || entry.json || entry.data;
    if (typeof body === 'string') {
      try {
        body = JSON.parse(body);
      } catch {
        body = null;
      }
    }
    if (!body || body.code !== 0) continue;
    for (const comment of body.data?.comments || []) add(comment, null);
  }
  return map;
}

function writeJson(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`, 'utf8');
}

async function applyCooldown(outputRoot, cooldownMs, noteId) {
  if (!cooldownMs) return 0;
  fs.mkdirSync(outputRoot, { recursive: true });
  const file = path.join(outputRoot, '.xhs-comments-rate-limit.json');
  let lastStartedAt = 0;
  try {
    const state = JSON.parse(fs.readFileSync(file, 'utf8'));
    lastStartedAt = Number(state.last_started_at || 0);
  } catch {
    lastStartedAt = 0;
  }
  const waitMs = Math.max(0, cooldownMs - (Date.now() - lastStartedAt));
  if (waitMs > 0) await delay(waitMs);
  writeJson(file, {
    last_started_at: Date.now(),
    last_note_id: noteId,
    cooldown_ms: cooldownMs,
  });
  return waitMs;
}

function buildSecurityStateScript() {
  return String.raw`
(() => {
  const text = (document.body?.innerText || '').replace(/\s+/g, ' ').trim();
  const blocked = /Security Verification|Request too frequent|安全验证|访问频繁|操作频繁|请稍后|captcha|验证/.test(text)
    || /website-login\/captcha|verifyUuid|verifyType|captcha/i.test(location.href);
  return {
    blocked,
    title: document.title || '',
    url: location.href,
    text: text.slice(0, 240),
  };
})()
`;
}

function checkSecurityBlock(session, stage) {
  let state;
  try {
    state = runBrowser(session, ['eval', buildSecurityStateScript()], { json: true, allowFail: true });
  } catch {
    return;
  }
  if (!state?.blocked) return;
  throw new Error(`Xiaohongshu security verification detected ${stage}. Stop immediately and retry later. title=${state.title || ''} url=${sanitizeUrl(state.url || '')} text=${state.text || ''}`);
}

function mergeComments(domComments, apiMap) {
  let apiMatched = 0;
  const merged = domComments.map((comment) => {
    const api = apiMap.get(comment.id);
    if (!api) return comment;
    apiMatched += 1;
    return {
      ...comment,
      text: api.text || comment.text,
      likes: api.likes ?? comment.likes,
      time: comment.time || api.create_time_iso || null,
      parent_id: comment.parent_id || api.parent_id || null,
      ip_location: api.ip_location,
      create_time: api.create_time,
      create_time_iso: api.create_time_iso,
      target_comment_id: api.target_comment_id,
      show_tags: api.show_tags,
      api_content: api.api_content,
      user: Object.keys(api.user || {}).length ? api.user : comment.user,
      pictures: api.pictures?.length ? api.pictures : comment.pictures,
    };
  });
  return { merged, apiMatched };
}

async function downloadCommentImages(comments, noteDir, imageDelayMs) {
  const imageDir = path.join(noteDir, 'comment-images');
  let saved = 0;
  let attempted = 0;
  for (let i = 0; i < comments.length; i += 1) {
    const comment = comments[i];
    for (let j = 0; j < (comment.pictures || []).length; j += 1) {
      const pic = comment.pictures[j];
      if (!pic.url) continue;
      if (attempted > 0 && imageDelayMs > 0) await delay(imageDelayMs);
      attempted += 1;
      const imageUrl = pic.url.startsWith('//') ? `https:${pic.url}` : pic.url;
      const ext = path.extname(new URL(imageUrl).pathname) || '.webp';
      const file = path.join(imageDir, `comment_${String(i + 1).padStart(3, '0')}_${comment.id}_${j + 1}${ext}`);
      try {
        fs.mkdirSync(imageDir, { recursive: true });
        const response = await fetch(imageUrl, { headers: { referer: 'https://www.xiaohongshu.com/' } });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const buffer = Buffer.from(await response.arrayBuffer());
        fs.writeFileSync(file, buffer);
        pic.local_path = file;
        pic.size_bytes = buffer.length;
        saved += 1;
      } catch (error) {
        pic.download_error = String(error.message || error);
      }
    }
  }
  return saved;
}

function updateSnapshot(snapshotFile, update) {
  let snapshot = {};
  if (fs.existsSync(snapshotFile)) {
    try {
      snapshot = JSON.parse(fs.readFileSync(snapshotFile, 'utf8'));
    } catch {
      snapshot = {};
    }
  }
  writeJson(snapshotFile, { ...snapshot, ...update });
}

function buildLoadAndExtractScript(opts) {
  const maxScrollRounds = Math.max(1, opts.maxScrollRounds);
  const maxReplyRounds = Math.max(0, opts.maxReplyRounds);
  const scrollDelayMs = Math.max(800, opts.scrollDelayMs);
  const replyDelayMs = Math.max(250, opts.replyDelayMs);
  const replyBeforeClickMs = Math.max(120, Math.floor(replyDelayMs / 3));
  const replyRoundDelayMs = Math.max(900, Math.floor(replyDelayMs * 1.5));
  return String.raw`
(async () => {
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
  const securityText = clean(document.body?.innerText || '');
  const securityBlock = /Security Verification|Request too frequent|安全验证|访问频繁|操作频繁|请稍后|captcha|验证/.test(securityText)
    || /website-login\/captcha|verifyUuid|verifyType|captcha/i.test(location.href);
  if (securityBlock) {
    return { securityBlock, title: document.title || '', dom_count: 0, top_level_count: 0, reply_count: 0, comments: [], tail_text: securityText.slice(0, 240) };
  }
  const scroller = document.querySelector('.note-scroller') || document.scrollingElement || document.documentElement;
  let stable = 0;
  let last = document.querySelectorAll('.parent-comment').length;
  for (let i = 0; i < ${maxScrollRounds}; i += 1) {
    scroller.scrollTop = scroller.scrollHeight;
    scroller.dispatchEvent(new Event('scroll', { bubbles: true }));
    scroller.dispatchEvent(new WheelEvent('wheel', { deltaY: 1800, bubbles: true, cancelable: true }));
    await wait(${scrollDelayMs});
    const count = document.querySelectorAll('.parent-comment').length;
    const tail = clean(scroller.innerText || document.body.innerText).slice(-140);
    if (count === last) stable += 1; else stable = 0;
    last = count;
    if (stable >= 4 || /THE END|没有更多|到底了/i.test(tail)) break;
  }

  for (let round = 0; round < ${maxReplyRounds}; round += 1) {
    const expanders = Array.from(scroller.querySelectorAll('button, [role="button"], span, div')).filter((el) => {
      if (!(el instanceof HTMLElement)) return false;
      const text = clean(el.textContent);
      return /^展开\s*\d+\s*条回复$/.test(text) || /^展开更多回复$/.test(text) || /^查看.*回复$/.test(text);
    });
    if (!expanders.length) break;
    for (const el of expanders) {
      el.scrollIntoView({ block: 'center' });
      await wait(${replyBeforeClickMs});
      el.click();
      await wait(${replyDelayMs});
    }
    scroller.scrollTop = scroller.scrollHeight;
    scroller.dispatchEvent(new Event('scroll', { bubbles: true }));
    await wait(${replyRoundDelayMs});
  }

  const pickText = (root, selectors) => {
    for (const selector of selectors) {
      const el = root.querySelector(selector);
      const text = clean(el?.textContent);
      if (text) return text;
    }
    return '';
  };
  const parseLikes = (text) => {
    const value = clean(text);
    if (!value) return null;
    if (/^\d+$/.test(value)) return Number(value);
    const match = value.match(/(\d+(?:\.\d+)?)(万|k|K)?/);
    if (!match) return null;
    const num = Number(match[1]);
    return match[2] === '万' ? Math.round(num * 10000) : /k/i.test(match[2] || '') ? Math.round(num * 1000) : num;
  };
  const commentNodes = Array.from(document.querySelectorAll('[id^="comment-"]'));
  const comments = commentNodes.map((node, index) => {
    const id = node.id.replace(/^comment-/, '');
    const parentBox = node.closest('.parent-comment');
    const firstInParent = parentBox?.matches('[id^="comment-"]') ? parentBox : parentBox?.querySelector('[id^="comment-"]');
    const topLevelId = firstInParent?.id?.replace(/^comment-/, '') || null;
    const isReply = Boolean(topLevelId && topLevelId !== id);
    const parentId = isReply ? topLevelId : null;
    const links = Array.from(node.querySelectorAll('a[href*="/user/profile/"]'));
    const profileHref = links[0]?.href || '';
    const userId = profileHref.match(/\/user\/profile\/([^/?#]+)/)?.[1] || null;
    return {
      id,
      rank: index + 1,
      level: isReply ? 2 : 1,
      parent_id: parentId,
      author: pickText(node, ['.name', '.author', '.user-name', 'a[href*="/user/profile/"]']),
      user_id: userId,
      profile_url: profileHref ? profileHref.split('?')[0] : null,
      text: pickText(node, ['.content', '.comment-content', '.note-text', '.desc']),
      likes: parseLikes(pickText(node, ['.like-wrapper', '.like-count', '.interactions'])),
      time: pickText(node, ['.date', '.time', '.location']),
      at_users: Array.from(node.querySelectorAll('a')).map((a) => clean(a.textContent)).filter((text) => text.startsWith('@')),
      pictures: [],
      raw_dom_text: clean(node.innerText).slice(0, 2000),
    };
  });
  return {
    title: clean(document.querySelector('#detail-title, .title, h1')?.textContent),
    dom_count: comments.length,
    top_level_count: comments.filter((comment) => comment.level === 1).length,
    reply_count: comments.filter((comment) => comment.level > 1).length,
    comments,
    tail_text: clean(scroller.innerText || document.body.innerText).slice(-200),
  };
})()
`;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) {
    usage();
    return;
  }
  if (!opts.noteUrl) {
    usage();
    throw new Error('Missing signed note URL');
  }
  const noteId = parseNoteId(opts.noteUrl, opts.noteId);
  if (!noteId) throw new Error('Unable to parse note id. Pass --note-id <id>.');

  const session = opts.session || `xhs-comments-${noteId.slice(-6)}-${Date.now().toString(36)}`;
  const outputRoot = path.resolve(opts.output);
  const noteDir = path.join(outputRoot, noteId);
  fs.mkdirSync(noteDir, { recursive: true });
  const cooldownWaitMs = await applyCooldown(outputRoot, opts.cooldownMs, noteId);

  let extraction;
  const extraApiEntries = [];
  try {
    runBrowser(session, ['open', 'about:blank'], { allowFail: true });
    runBrowser(session, ['network', '--filter', 'comments'], { allowFail: true });
    runBrowser(session, ['open', opts.noteUrl]);
    checkSecurityBlock(session, 'after opening the note');
    runBrowser(session, ['wait', 'selector', '.parent-comment', '--timeout', '25000'], { allowFail: true });
    checkSecurityBlock(session, 'while waiting for comments');
    const hasCommentRoot = runBrowser(session, ['eval', 'Boolean(document.querySelector(".parent-comment"))'], { json: true, allowFail: true });
    if (!hasCommentRoot) throw new Error('Comment root selector .parent-comment was not found. The page may be blocked, unloaded, or the selector changed.');
    const token = xsecTokenOf(opts.noteUrl);
    if (opts.fetchFirstPageApi && token) {
      try {
        const firstPage = runBrowser(session, ['eval', firstPageFetchScript(noteId, token)], { json: true });
        if (firstPage?.code === 0) {
          extraApiEntries.push({
            url: `https://edith.xiaohongshu.com/api/sns/web/v2/comment/page?note_id=${noteId}&cursor=&top_comment_id=`,
            body: firstPage,
          });
        }
      } catch {
        // Continue with DOM extraction and cached network entries.
      }
    }
    runBrowser(session, ['network', '--filter', 'comments'], { allowFail: true });
    extraction = runBrowser(session, ['eval', buildLoadAndExtractScript(opts)], { json: true });
    if (extraction?.securityBlock) {
      throw new Error(`Xiaohongshu security verification detected during extraction. Stop immediately and retry later. title=${extraction.title || ''} text=${extraction.tail_text || ''}`);
    }
    runBrowser(session, ['network', '--filter', 'comments'], { allowFail: true });
  } finally {
    if (!opts.keepSession) runBrowser(session, ['close'], { allowFail: true });
  }

  const apiMap = collectApiComments(cachePath(session), extraApiEntries);
  const { merged, apiMatched } = mergeComments(extraction.comments || [], apiMap);
  const imagesSaved = opts.downloadImages ? await downloadCommentImages(merged, noteDir, opts.imageDelayMs) : 0;
  const topLevel = merged.filter((comment) => comment.level === 1).length;
  const replies = merged.filter((comment) => comment.level > 1).length;

  const meta = {
    source: 'opencli browser xiaohongshu comments',
    captured_at: new Date().toISOString(),
    note_id: noteId,
    note_url: sanitizeUrl(opts.noteUrl),
    session,
    dom_count: extraction.dom_count,
    comments_saved: merged.length,
    comments_top_level: topLevel,
    comments_replies: replies,
    api_comments_seen: apiMap.size,
    api_matched: apiMatched,
    empty_text_comments: merged.filter((comment) => !comment.text).length,
    comment_images_saved: imagesSaved,
    cooldown_ms: opts.cooldownMs,
    cooldown_wait_ms: cooldownWaitMs,
    scroll_delay_ms: opts.scrollDelayMs,
    reply_delay_ms: opts.replyDelayMs,
    image_delay_ms: opts.imageDelayMs,
    max_scroll_rounds: opts.maxScrollRounds,
    max_reply_rounds: opts.maxReplyRounds,
    fetch_first_page_api: opts.fetchFirstPageApi,
    title: extraction.title || null,
    tail_text: extraction.tail_text || '',
  };

  const commentsFile = path.join(noteDir, 'comments.json');
  const fullFile = path.join(noteDir, 'comments-full.json');
  writeJson(commentsFile, merged);
  writeJson(fullFile, { meta, comments: merged });

  updateSnapshot(path.join(noteDir, 'note-snapshot.json'), {
    comments_saved: merged.length,
    comments_file: commentsFile,
    comments_full_file: fullFile,
    comments_top_level: topLevel,
    comments_replies: replies,
    comment_images_dir: path.join(noteDir, 'comment-images'),
    comment_images_saved: imagesSaved,
    comments_api_matched: apiMatched,
    comments_cooldown_ms: opts.cooldownMs,
    comments_scroll_delay_ms: opts.scrollDelayMs,
    comments_reply_delay_ms: opts.replyDelayMs,
  });

  console.log(JSON.stringify({
    note_id: noteId,
    comments_saved: merged.length,
    comments_top_level: topLevel,
    comments_replies: replies,
    api_matched: apiMatched,
    comment_images_saved: imagesSaved,
    cooldown_wait_ms: cooldownWaitMs,
    comments_file: commentsFile,
    comments_full_file: fullFile,
  }, null, 2));
}

main().catch((error) => {
  console.error(error.stack || error.message || error);
  process.exit(1);
});
