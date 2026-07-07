#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PY_SCRIPT = path.join(__dirname, "download_home_videos.py");

function usage() {
  console.log(`Usage: node download-home-video.mjs <profile-url-or-user-id> [options]

Options:
  --output <dir>        Exact creator output root. Default: downloads/xiaohongshu/xhs_<user_id>
  --index <n>           Start from the nth latest candidate. Default: 1
  --limit <n>           Profile notes to inspect. Default: 20
  --profile-order       Use raw profile order instead of note-id time sorting
  --skip-download       Write snapshot without downloading media
  --fill-count          Keep trying later candidates after failures
  --count <n>           Number of videos to download. Default: 1
  --proxy-url <url>     web-access CDP proxy URL. Default: http://127.0.0.1:3456
  --cdp-url <url>       Deprecated compatibility option; ignored by link extraction
  -h, --help            Show this help
`);
}

function parseArgs(argv) {
  const opts = {
    index: "1",
    limit: "20",
    count: "1",
    pass: [],
  };
  const positional = [];
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--help" || arg === "-h") opts.help = true;
    else if (arg === "--output") opts.output = argv[++i];
    else if (arg === "--index") opts.index = argv[++i];
    else if (arg === "--limit") opts.limit = argv[++i];
    else if (arg === "--count") opts.count = argv[++i];
    else if (arg === "--profile-order") opts.profileOrder = true;
    else if (arg === "--skip-download") opts.skipDownload = true;
    else if (arg === "--fill-count") opts.fillCount = true;
    else if (arg === "--proxy-url") opts.proxyUrl = argv[++i];
    else if (arg === "--cdp-url") opts.cdpUrl = argv[++i];
    else if (arg === "--no-verify-click") opts.noVerifyClick = true;
    else opts.pass.push(arg);
  }
  opts.profile = opts.pass[0] || positional[0];
  return opts;
}

const opts = parseArgs(process.argv.slice(2));
if (opts.help) {
  usage();
  process.exit(0);
}
if (!opts.profile) {
  usage();
  process.exit(2);
}

const args = [
  PY_SCRIPT,
  opts.profile,
  "--count",
  opts.count,
  "--index",
  opts.index,
  "--profile-limit",
  opts.limit,
  "--emit-single-summary",
];
if (opts.output) args.push("--creator-output-root", opts.output);
if (opts.profileOrder) args.push("--profile-order");
if (opts.skipDownload) args.push("--skip-download");
if (opts.fillCount) args.push("--fill-count");
if (opts.proxyUrl) args.push("--proxy-url", opts.proxyUrl);
if (opts.cdpUrl) args.push("--cdp-url", opts.cdpUrl);
if (opts.noVerifyClick) args.push("--no-verify-click");

const python = process.env.PYTHON || "python";
const result = spawnSync(python, args, {
  encoding: "utf8",
  stdio: "inherit",
  windowsHide: true,
});
if (result.error) {
  console.error(result.error.stack || result.error.message || result.error);
  process.exit(2);
}
process.exit(result.status ?? 1);
