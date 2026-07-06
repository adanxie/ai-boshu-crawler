#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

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

function usage() {
  console.log(`Usage: node download-home-video.mjs <profile-url-or-user-id> [options]

Options:
  --output <dir>        Output root. Default: .tmp/xhs-download
  --index <n>           Nth video note after selection sorting. Default: 1
  --limit <n>           Profile notes to inspect. Default: 20
  --profile-order       Use the raw profile order instead of note-id time sorting
  --include-comments    Run the companion full-comments downloader
  --skip-download       Write snapshot without downloading media
  -h, --help            Show this help
`);
}

function parseArgs(argv) {
  const opts = {
    output: '.tmp/xhs-download',
    index: 1,
    limit: 20,
    profileOrder: false,
    includeComments: false,
    skipDownload: false,
  };
  const positional = [];
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--help' || arg === '-h') opts.help = true;
    else if (arg === '--output') opts.output = argv[++i];
    else if (arg === '--index') opts.index = Number(argv[++i]);
    else if (arg === '--limit') opts.limit = Number(argv[++i]);
    else if (arg === '--profile-order') opts.profileOrder = true;
    else if (arg === '--include-comments') opts.includeComments = true;
    else if (arg === '--skip-download') opts.skipDownload = true;
    else positional.push(arg);
  }
  opts.profile = positional[0];
  if (!Number.isInteger(opts.index) || opts.index < 1) throw new Error('--index must be a positive integer');
  if (!Number.isInteger(opts.limit) || opts.limit < 1) throw new Error('--limit must be a positive integer');
  return opts;
}

function sleep(ms) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}

function redactArg(value) {
  return String(value).replace(/xsec_token=[^&\s]+/g, 'xsec_token=<redacted>');
}

function run(args, { json = false, inherit = false, retries = 0 } = {}) {
  let lastError;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    const result = spawnSync(OPENCLI.command, [...OPENCLI.prefix, ...args], {
      encoding: 'utf8',
      stdio: inherit ? 'inherit' : ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
      maxBuffer: 64 * 1024 * 1024,
    });
    if (inherit && result.stdout) process.stdout.write(result.stdout);
    if (inherit && result.stderr) process.stderr.write(result.stderr);
    if (result.error) throw result.error;
    if (result.status === 0) {
      if (inherit) return null;
      const stdout = result.stdout || '';
      return json ? parseJson(stdout) : stdout;
    }
    const output = result.stderr || result.stdout || '';
    const hint = /user store was not found|Security Verification|too frequent/i.test(output)
      ? '\nHint: Xiaohongshu may be showing security verification or request-frequency protection. Wait or solve the browser verification, then retry.'
      : '';
    lastError = new Error(`opencli ${args.map(redactArg).join(' ')} failed with exit code ${result.status}\n${output}${hint}`);
    if (attempt < retries) sleep(1200 * (attempt + 1));
  }
  throw lastError;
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

function normalizeNoteDetail(raw) {
  if (Array.isArray(raw)) return raw[0] || {};
  return raw || {};
}

function walkFiles(dir) {
  if (!fs.existsSync(dir)) return [];
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === 'comment-images') continue;
      out.push(...walkFiles(full));
    } else {
      const stat = fs.statSync(full);
      out.push({
        name: entry.name,
        path: full,
        relative_path: path.relative(dir, full).replaceAll('\\', '/'),
        size_bytes: stat.size,
      });
    }
  }
  return out.sort((a, b) => a.relative_path.localeCompare(b.relative_path));
}

function writeJson(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`, 'utf8');
}

function noteIdOf(note) {
  return note.id || note.note_id || note.noteId || note.note_id_str;
}

function noteUrlOf(note) {
  return note.url || note.note_url || note.noteUrl || note.link;
}

function noteTypeOf(note) {
  return String(note.type || note.note_type || '').toLowerCase();
}

function noteCreatedAtMs(note) {
  const id = String(noteIdOf(note) || '');
  const match = id.match(/^([0-9a-fA-F]{8})/);
  if (!match) return null;
  const seconds = Number.parseInt(match[1], 16);
  if (!Number.isFinite(seconds)) return null;
  const ms = seconds * 1000;
  const min = Date.UTC(2010, 0, 1);
  const max = Date.now() + 366 * 24 * 60 * 60 * 1000;
  return ms >= min && ms <= max ? ms : null;
}

function rankVideos(notes, useProfileOrder) {
  const videos = notes
    .map((note, profileRank) => ({ note, profileRank, createdAtMs: noteCreatedAtMs(note) }))
    .filter(({ note }) => noteTypeOf(note) === 'video' || note.video || /\.(mp4)(\?|$)/i.test(String(note.cover || '')));
  if (useProfileOrder) return videos;
  return videos.sort((a, b) => {
    const at = a.createdAtMs ?? 0;
    const bt = b.createdAtMs ?? 0;
    if (bt !== at) return bt - at;
    return a.profileRank - b.profileRank;
  });
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) {
    usage();
    return;
  }
  if (!opts.profile) {
    usage();
    throw new Error('Missing profile URL or user id');
  }

  const outputRoot = path.resolve(opts.output);
  fs.mkdirSync(outputRoot, { recursive: true });

  const notes = run(['xiaohongshu', 'user', opts.profile, '--limit', String(opts.limit), '-f', 'json'], { json: true, retries: 2 });
  const list = Array.isArray(notes) ? notes : (notes.notes || notes.data || []);
  const rankedVideos = rankVideos(list, opts.profileOrder);
  if (!rankedVideos.length) throw new Error(`No video notes found in the first ${opts.limit} profile notes`);

  const selectedEntry = rankedVideos[opts.index - 1];
  if (!selectedEntry) throw new Error(`Only ${rankedVideos.length} video notes found; --index ${opts.index} is out of range`);
  const selected = selectedEntry.note;

  const noteId = noteIdOf(selected);
  const signedUrl = noteUrlOf(selected);
  if (!noteId) throw new Error('Selected note has no note id');
  if (!signedUrl) throw new Error('Selected note has no signed URL; download cannot continue');

  const noteDir = path.join(outputRoot, noteId);
  fs.mkdirSync(noteDir, { recursive: true });

  if (!opts.skipDownload) {
    run(['xiaohongshu', 'download', signedUrl, '--output', outputRoot, '-f', 'json'], { inherit: true });
  }

  let detail = {};
  try {
    detail = normalizeNoteDetail(run(['xiaohongshu', 'note', signedUrl, '-f', 'json'], { json: true }));
  } catch (error) {
    detail = { error: String(error.message || error) };
  }

  const snapshot = {
    source: 'opencli xiaohongshu',
    captured_at: new Date().toISOString(),
    profile_input: opts.profile,
    note_id: noteId,
    note_url: sanitizeUrl(signedUrl),
    selected_index: opts.index,
    selected_profile_rank: selectedEntry.profileRank + 1,
    selection_strategy: opts.profileOrder ? 'profile_order' : 'note_id_timestamp_desc',
    inferred_created_at: selectedEntry.createdAtMs ? new Date(selectedEntry.createdAtMs).toISOString() : null,
    type: selected.type || detail.type || 'video',
    title: detail.title || selected.title || '',
    author: detail.author || selected.author || selected.user || '',
    content: detail.content || detail.desc || selected.content || selected.desc || '',
    tags: detail.tags || selected.tags || [],
    metrics: {
      likes: detail.likes ?? selected.likes ?? selected.liked_count ?? null,
      collects: detail.collects ?? selected.collects ?? selected.collected_count ?? null,
      comments: detail.comments ?? selected.comments ?? selected.comment_count ?? null,
    },
    media_files: walkFiles(noteDir).filter((file) => file.name !== 'note-snapshot.json' && !file.name.startsWith('comments')),
    raw_note_fields: {
      user_result: Object.fromEntries(Object.entries(selected).filter(([key]) => key !== 'url' && key !== 'note_url')),
      note_result: Object.fromEntries(Object.entries(detail).filter(([key]) => !/url|token/i.test(key))),
    },
    selection_candidates: rankedVideos.slice(0, 10).map((entry, index) => ({
      selection_rank: index + 1,
      profile_rank: entry.profileRank + 1,
      id: noteIdOf(entry.note),
      title: entry.note.title || '',
      type: entry.note.type || '',
      inferred_created_at: entry.createdAtMs ? new Date(entry.createdAtMs).toISOString() : null,
      note_url: sanitizeUrl(noteUrlOf(entry.note)),
    })),
  };

  const snapshotFile = path.join(noteDir, 'note-snapshot.json');
  writeJson(snapshotFile, snapshot);

  if (opts.includeComments) {
    const commentsScript = path.resolve(__dirname, '..', '..', 'xiaohongshu-video-comments-download', 'scripts', 'download-video-comments.mjs');
    const nodeBin = process.execPath;
    const result = spawnSync(nodeBin, [commentsScript, signedUrl, '--output', outputRoot], {
      encoding: 'utf8',
      stdio: 'inherit',
      windowsHide: true,
    });
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(`comments downloader failed with exit code ${result.status}`);
  }

  console.log(JSON.stringify({
    note_id: noteId,
    title: snapshot.title,
    note_dir: noteDir,
    snapshot_file: snapshotFile,
    media_files: snapshot.media_files.length,
    comments_included: opts.includeComments,
  }, null, 2));
}

main().catch((error) => {
  console.error(error.stack || error.message || error);
  process.exit(1);
});
