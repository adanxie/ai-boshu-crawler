import argparse
import html
import json
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import download_bili_following_latest as bili
import platform_schema as ps
from sync_feishu_transcript_docs_to_local import (
    extract_readable_transcript_markdown,
    run_docs_fetch,
)


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent
MANIFEST_ROOT = ROOT / "downloads" / "manifests"
TRANSCRIPT_FIELD = "视频口播稿"
DOC_VERIFY_ATTEMPTS = 4
DOC_VERIFY_DELAY_SECONDS = 2.0

TRANSCRIPT_FIELD_SPEC = {
    "type": "text",
    "name": TRANSCRIPT_FIELD,
    "style": {"type": "url"},
    "description": "飞书文档 URL；文档内存放排版后的完整视频口播稿。",
}

VIDEO_FIELDS = [
    "视频标题",
    "平台",
    "平台视频ID",
    "视频链接",
    "关联博主",
    "发布时间",
    "时长秒",
    "内容摘要",
    "关键要点",
    "清洗文案路径",
    "原始文案路径",
    "视频文案路径",
    TRANSCRIPT_FIELD,
]

CREATOR_FIELDS = ["博主名称"]


def apply_parent_destination(args, config):
    if args.parent_token or args.parent_position:
        return
    transcript_docs = config.get("transcript_docs") or {}
    if not isinstance(transcript_docs, dict):
        raise RuntimeError("feishu-base-config.json transcript_docs must be an object")
    args.parent_token = transcript_docs.get("parent_token")
    args.parent_position = transcript_docs.get("parent_position")


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts_slug():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def retryable_lark_error(exc):
    text = str(exc)
    return any(
        token in text
        for token in ['"retryable": true', "rate_limit", "99991400", "1254291", '"subtype": "timeout"', "server time out"]
    )


def retry_delay(base_delay, attempt):
    return min(float(base_delay) * (2 ** attempt), 180.0)


def run_command_with_retry(args, *, timeout, attempts, base_delay):
    last_exc = None
    for attempt in range(max(1, attempts)):
        try:
            return bili.run_command(args, timeout=timeout)
        except RuntimeError as exc:
            last_exc = exc
            if attempt >= attempts - 1 or not retryable_lark_error(exc):
                raise
            delay = retry_delay(base_delay, attempt)
            print(f"[warn] retryable lark-cli error, retrying in {delay:.1f}s ({attempt + 1}/{attempts})", file=sys.stderr)
            time.sleep(delay)
    raise last_exc


def run_lark_with_retry(config, base_args, *, timeout, attempts, base_delay):
    last_exc = None
    for attempt in range(max(1, attempts)):
        try:
            return bili.run_lark(config, base_args, timeout=timeout)
        except RuntimeError as exc:
            last_exc = exc
            if attempt >= attempts - 1 or not retryable_lark_error(exc):
                raise
            delay = retry_delay(base_delay, attempt)
            print(f"[warn] retryable base write error, retrying in {delay:.1f}s ({attempt + 1}/{attempts})", file=sys.stderr)
            time.sleep(delay)
    raise last_exc


def is_empty(value):
    return value is None or value == "" or value == []


def cell_has_platform(value, platform):
    if platform == "all":
        return True
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                text = item.get("text") or item.get("name") or item.get("value")
            else:
                text = item
            if str(text or "").strip() == platform:
                return True
        return False
    return str(value or "").strip() == platform


def infer_platform(row):
    platform = ps.first_platform(row.get("平台"))
    if platform:
        return platform
    if row.get("平台视频ID"):
        return "抖音"
    return ""


def extract_url(value):
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"\]\((https?://[^)]+)\)", text)
    if match:
        return match.group(1).strip()
    match = re.search(r"https?://\S+", text)
    return match.group(0).rstrip(").,，。") if match else text


def resolve_path(value):
    text = str(value or "").strip()
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        path = ROOT / path
    return path


def pick_transcript_path(row):
    for field in ["清洗文案路径", "原始文案路径", "视频文案路径"]:
        path = resolve_path(row.get(field))
        if path and path.exists() and path.is_file():
            return field, path
    return None, None


def read_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def clean_transcript_paragraphs(text):
    text = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            lines.append("")
            continue
        if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?\s*-->\s*.+", line):
            continue
        if re.fullmatch(r"\d+", line):
            continue
        if line.startswith("## Source subtitle"):
            continue
        lines.append(re.sub(r"\s+", " ", line))

    paragraphs = []
    current = []
    current_len = 0
    marker_re = re.compile(r"^(第[一二三四五六七八九十]+[题部分]|最后|总结|结论|首先|其次|然后|另外|所以|但|而且|比如)")

    def flush_current():
        nonlocal current, current_len
        if current:
            paragraphs.append(" ".join(current).strip())
            current = []
            current_len = 0

    for line in lines:
        if not line:
            flush_current()
            continue
        if current and (marker_re.match(line) or current_len + len(line) > 260):
            flush_current()
        current.append(line)
        current_len += len(line)
    flush_current()

    if not paragraphs and text.strip():
        paragraphs = [re.sub(r"\s+", " ", text.strip())]

    output = []
    for paragraph in paragraphs:
        if len(paragraph) <= 700:
            output.append(paragraph)
            continue
        sentences = re.split(r"(?<=[。！？!?；;])\s*", paragraph)
        chunk = ""
        for sentence in sentences:
            if not sentence:
                continue
            if chunk and len(chunk) + len(sentence) > 700:
                output.append(chunk.strip())
                chunk = sentence
            else:
                chunk += sentence
        if chunk:
            output.append(chunk.strip())

    return [item for item in output if item]


def compact_text(value):
    if isinstance(value, list):
        return "\n".join(str(item) for item in value if item)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value or "").strip()


def split_text_blocks(value):
    text = compact_text(value)
    if not text:
        return []
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        line = raw.strip()
        if line:
            lines.append(line)
    if len(lines) > 1:
        return lines
    parts = re.split(r"(?<=[。！？!?；;])\s*", text)
    return [part.strip() for part in parts if part.strip()] or [text]


def load_curation_file(path):
    if not path:
        return {}
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "records" in payload:
        payload = payload["records"]
    if not isinstance(payload, dict):
        raise ValueError("--curation-file must be a JSON object or {'records': {...}}")
    return payload


def curation_for_row(curations, row):
    keys = [
        row.get("_record_id"),
        row.get("平台视频ID"),
        row.get("视频标题"),
    ]
    for key in keys:
        if key and str(key) in curations:
            value = curations[str(key)]
            if not isinstance(value, dict):
                raise ValueError(f"curation for {key} must be an object")
            return value
    return {}


def auto_readable_sections(paragraphs):
    if not paragraphs:
        return [{"heading": "整理稿", "paragraphs": ["本地口播稿为空。"]}]
    if len(paragraphs) <= 80:
        return [{"heading": "整理稿", "paragraphs": paragraphs}]

    sections = []
    chunk_size = 80
    for start in range(0, len(paragraphs), chunk_size):
        chunk = paragraphs[start : start + chunk_size]
        end = start + len(chunk)
        sections.append({"heading": f"整理稿（第 {start + 1}-{end} 段）", "paragraphs": chunk})
    return sections


def normalize_readable_sections(curation, paragraphs):
    sections = curation.get("readable_sections")
    if sections:
        normalized = []
        for index, section in enumerate(sections, start=1):
            if isinstance(section, str):
                normalized.append({"heading": f"第 {index} 节", "paragraphs": [section]})
                continue
            heading = str(section.get("heading") or f"第 {index} 节")
            paras = section.get("paragraphs") or section.get("content") or []
            if isinstance(paras, str):
                paras = split_text_blocks(paras)
            normalized.append({"heading": heading, "paragraphs": [str(item).strip() for item in paras if str(item).strip()]})
        return normalized
    return auto_readable_sections(paragraphs)


def xml_paragraph_blocks(value, empty_text):
    blocks = split_text_blocks(value)
    if not blocks:
        return [f"<p>{xml_text(empty_text)}</p>"]
    if len(blocks) == 1:
        return [f"<p>{xml_text(blocks[0])}</p>"]
    return ["<ul>"] + [f"<li>{xml_text(item)}</li>" for item in blocks] + ["</ul>"]


def xml_readable_sections(sections):
    body = []
    for section in sections:
        heading = section.get("heading") or "整理稿"
        body.append(f"<h3>{xml_text(heading)}</h3>")
        paragraphs = section.get("paragraphs") or []
        if not paragraphs:
            body.append("<p>暂无内容。</p>")
        else:
            body.extend(f"<p>{xml_text(paragraph)}</p>" for paragraph in paragraphs)
    return body


def apply_paragraph_limit(paragraphs, limit):
    if limit is None or limit < 0 or len(paragraphs) <= limit:
        return paragraphs, False
    return paragraphs[:limit], True


def xml_text(value):
    return html.escape(str(value or ""), quote=True)


def xml_url(value):
    return html.escape(extract_url(value), quote=True)


def creator_names(row, creators_by_record_id):
    names = []
    for item in row.get("关联博主") or []:
        if isinstance(item, dict):
            name = creators_by_record_id.get(item.get("id"))
            if name:
                names.append(name)
    return "、".join(names)


def doc_title(row, creators_by_record_id):
    platform = infer_platform(row) or "视频"
    creator = creator_names(row, creators_by_record_id)
    title = str(row.get("视频标题") or "").strip()
    video_id = str(row.get("平台视频ID") or "").strip()
    parts = [platform]
    if creator:
        parts.append(creator)
    if title:
        parts.append(title)
    elif video_id:
        parts.append(video_id)
    return " - ".join(parts)[:120].rstrip()


def build_doc_xml(
    row,
    source_field,
    source_path,
    transcript_text,
    creators_by_record_id,
    curation=None,
    max_readable_paragraphs=None,
    max_raw_paragraphs=None,
):
    curation = curation or {}
    title = doc_title(row, creators_by_record_id)
    platform = infer_platform(row)
    creator = creator_names(row, creators_by_record_id)
    video_id = row.get("平台视频ID") or ""
    video_url = xml_url(row.get("视频链接"))
    paragraphs = clean_transcript_paragraphs(transcript_text)
    agent_assisted = bool(curation.get("readable_sections"))
    readable_input = paragraphs
    readable_truncated = False
    if not agent_assisted:
        readable_input, readable_truncated = apply_paragraph_limit(paragraphs, max_readable_paragraphs)
    raw_paragraphs, raw_truncated = apply_paragraph_limit(paragraphs, max_raw_paragraphs)
    readable_sections = normalize_readable_sections(curation, readable_input)
    quality_note = compact_text(curation.get("quality_note"))

    info_rows = [
        ("平台", platform),
        ("博主", creator),
        ("视频标题", row.get("视频标题") or ""),
        ("平台视频ID", video_id),
        ("发布时间", row.get("发布时间") or ""),
        ("时长秒", row.get("时长秒") if row.get("时长秒") is not None else ""),
        ("口播稿来源", source_field),
        ("本地来源路径", str(source_path)),
        ("可读稿生成方式", "agent 辅助精修" if agent_assisted else "自动清理分段"),
        ("发布到文档时间", now_str()),
    ]
    table_rows = "\n".join(
        f"<tr><td>{xml_text(key)}</td><td>{xml_text(value)}</td></tr>" for key, value in info_rows if not is_empty(value)
    )

    body = [
        f"<title>{xml_text(title)}</title>",
        "<h1>视频口播稿</h1>",
        "<h2>基本信息</h2>",
        "<table><tbody>",
        table_rows,
        "</tbody></table>",
    ]
    if video_url:
        body.extend(["<h2>原视频链接</h2>", f'<p><a type="url-preview" href="{video_url}">打开原视频</a></p>'])
    body.append("<h2>内容摘要</h2>")
    body.extend(xml_paragraph_blocks(row.get("内容摘要"), "Base 记录暂无内容摘要。"))
    body.append("<h2>关键要点</h2>")
    body.extend(xml_paragraph_blocks(row.get("关键要点"), "Base 记录暂无关键要点。"))
    body.append("<h2>口播稿（可读版）</h2>")
    if quality_note:
        body.extend(
            [
                '<callout emoji="📝" background-color="light-yellow" border-color="yellow">',
                f"<p>{xml_text(quality_note)}</p>",
                "</callout>",
            ]
        )
    if readable_truncated:
        body.append(
            f"<p>{xml_text(f'该视频转写稿较长，可读版仅展示前 {len(readable_input)} 段；完整稿请以本地来源文件为准。')}</p>"
        )
    body.extend(xml_readable_sections(readable_sections))
    body.append("<h2>原始转写稿与来源说明</h2>")
    body.append(f"<p>{xml_text(f'来源字段：{source_field}；本地路径：{source_path}')}</p>")
    if agent_assisted:
        body.append("<p>上方可读版由 agent 在原始转写稿基础上做保守整理，重点处理断句、分段、小标题和明显 ASR 错字；无法确认的内容不做强行改写。</p>")
    else:
        body.append("<p>上方可读版仅做规则分段和结构整理，未做语义级改写。</p>")
    body.append("<h3>原始转写稿</h3>")
    if raw_truncated:
        body.append(
            f"<p>{xml_text(f'原始转写稿共 {len(paragraphs)} 段，文档仅展示前 {len(raw_paragraphs)} 段；完整稿请查看上方本地路径。')}</p>"
        )
    if raw_paragraphs:
        body.extend(f"<p>{xml_text(paragraph)}</p>" for paragraph in raw_paragraphs)
    elif paragraphs:
        body.append("<p>原始转写稿正文已在文档中省略；完整稿请查看上方本地路径。</p>")
    else:
        body.append("<p>本地口播稿为空。</p>")
    return "\n".join(body)


def run_docs_create(config, xml_content, *, parent_token=None, parent_position=None, dry_run=False, attempts=6, base_delay=20.0):
    tmp_dir = ROOT / ".tmp-lark"
    tmp_dir.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".xml", dir=tmp_dir, delete=False) as handle:
        handle.write(xml_content)
        content_path = Path(handle.name)
    try:
        args = [
            "lark-cli",
            "--profile",
            config["profile"],
            "docs",
            "+create",
            "--api-version",
            "v2",
            "--as",
            "user",
            "--content",
            f"@{content_path.relative_to(ROOT)}",
            "--format",
            "json",
        ]
        if parent_token:
            args.extend(["--parent-token", parent_token])
        if parent_position:
            args.extend(["--parent-position", parent_position])
        if dry_run:
            args.append("--dry-run")
        result = run_command_with_retry(args, timeout=180, attempts=attempts, base_delay=base_delay)
        data = bili.safe_json_from_stdout(result.stdout)
        if not data.get("ok"):
            raise RuntimeError(f"docs +create returned not ok: {json.dumps(data, ensure_ascii=False)[:2000]}")
        return data
    finally:
        content_path.unlink(missing_ok=True)


def run_docs_update_overwrite(config, doc_url, xml_content, *, dry_run=False, attempts=6, base_delay=20.0):
    tmp_dir = ROOT / ".tmp-lark"
    tmp_dir.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".xml", dir=tmp_dir, delete=False) as handle:
        handle.write(xml_content)
        content_path = Path(handle.name)
    try:
        args = [
            "lark-cli",
            "--profile",
            config["profile"],
            "docs",
            "+update",
            "--api-version",
            "v2",
            "--as",
            "user",
            "--doc",
            doc_url,
            "--command",
            "overwrite",
            "--content",
            f"@{content_path.relative_to(ROOT)}",
            "--format",
            "json",
        ]
        if dry_run:
            args.append("--dry-run")
        result = run_command_with_retry(args, timeout=180, attempts=attempts, base_delay=base_delay)
        data = bili.safe_json_from_stdout(result.stdout)
        if not data.get("ok"):
            raise RuntimeError(f"docs +update returned not ok: {json.dumps(data, ensure_ascii=False)[:2000]}")
        return data
    finally:
        content_path.unlink(missing_ok=True)


def verify_published_transcript_doc(
    config,
    doc_url,
    expected_title,
    *,
    expected_document_id=None,
    attempts=DOC_VERIFY_ATTEMPTS,
    base_delay=DOC_VERIFY_DELAY_SECONDS,
):
    profile = str(config.get("profile") or "").strip()
    if not profile:
        raise RuntimeError("Missing lark-cli profile for transcript document verification")
    last_error = None
    for attempt in range(max(1, attempts)):
        try:
            document = run_docs_fetch(profile, doc_url, scope="full")
            if expected_document_id and document.document_id != expected_document_id:
                raise RuntimeError(
                    "Feishu document identity mismatch after publish: "
                    f"expected {expected_document_id}, got {document.document_id}"
                )
            title_match = re.search(
                r"^<title>(.*?)</title>\s*$",
                document.content,
                flags=re.MULTILINE,
            )
            actual_title = html.unescape(title_match.group(1)).strip() if title_match else ""
            if actual_title != expected_title:
                raise RuntimeError(
                    "Feishu document title mismatch after publish: "
                    f"expected {expected_title!r}, got {actual_title!r}"
                )
            extract_readable_transcript_markdown(document.content)
            return {
                "document_id": document.document_id,
                "revision_id": document.revision_id,
            }
        except Exception as exc:
            last_error = exc
            if attempt >= attempts - 1:
                break
            delay = retry_delay(base_delay, attempt)
            print(
                "[warn] transcript document read-back verification failed, "
                f"retrying in {delay:.1f}s ({attempt + 1}/{attempts}): {exc}",
                file=sys.stderr,
            )
            time.sleep(delay)
    raise RuntimeError(
        "Feishu transcript document failed read-back verification after "
        f"{max(1, attempts)} attempt(s): {last_error}"
    ) from last_error


def update_video_doc_url(config, record_id, doc_url, *, attempts=6, base_delay=20.0):
    tmp_dir = ROOT / ".tmp-lark"
    tmp_dir.mkdir(exist_ok=True)
    payload = {TRANSCRIPT_FIELD: doc_url}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", dir=tmp_dir, delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False)
        payload_path = Path(handle.name)
    try:
        return run_lark_with_retry(
            config,
            [
                "+record-upsert",
                "--as",
                "user",
                "--base-token",
                config["base_token"],
                "--table-id",
                config["tables"]["videos"]["table_id"],
                "--record-id",
                record_id,
                "--json",
                f"@{payload_path.relative_to(ROOT)}",
            ],
            timeout=60,
            attempts=attempts,
            base_delay=base_delay,
        )
    finally:
        payload_path.unlink(missing_ok=True)


def ensure_transcript_field(config, *, dry_run=False):
    table_id = config["tables"]["videos"]["table_id"]
    existing = bili.field_names(config, table_id)
    field = existing.get(TRANSCRIPT_FIELD)
    if field:
        return {"created": False, "field": field}
    if dry_run:
        return {"created": False, "would_create": True, "field": TRANSCRIPT_FIELD_SPEC}
    data = bili.run_lark(
        config,
        [
            "+field-create",
            "--as",
            "user",
            "--base-token",
            config["base_token"],
            "--table-id",
            table_id,
            "--json",
            json.dumps(TRANSCRIPT_FIELD_SPEC, ensure_ascii=False),
        ],
        timeout=120,
    )
    return {"created": True, "field": data.get("data", {}).get("field")}


def load_creators(config):
    table_id = config["tables"]["creators"]["table_id"]
    available = bili.field_names(config, table_id)
    fields = [field for field in CREATOR_FIELDS if field in available]
    rows = bili.list_records(config, table_id, fields)
    return {row["_record_id"]: row.get("博主名称") for row in rows}


def load_video_rows(config):
    table_id = config["tables"]["videos"]["table_id"]
    available = bili.field_names(config, table_id)
    fields = [field for field in VIDEO_FIELDS if field in available]
    rows = bili.list_records(config, table_id, fields)
    for row in rows:
        for field in VIDEO_FIELDS:
            row.setdefault(field, None)
    return rows


def select_rows(rows, args):
    selected = []
    for row in rows:
        if args.record_id and row.get("_record_id") != args.record_id:
            continue
        if args.platform != "all":
            if not cell_has_platform(row.get("平台"), args.platform):
                inferred = infer_platform(row)
                if inferred != args.platform:
                    continue
        selected.append(row)
    limit = args.max_records
    if limit is None and not args.record_id and not args.all:
        limit = 1
    return selected[:limit] if limit is not None else selected


def process_row(config, row, creators_by_record_id, curations, args):
    record_id = row["_record_id"]
    existing_url = extract_url(row.get(TRANSCRIPT_FIELD))
    if not existing_url and args.existing_only:
        return {
            "status": "skipped",
            "reason": "no_existing_doc_url",
            "record_id": record_id,
        }
    if existing_url and not args.overwrite and not args.update_existing:
        return {
            "status": "skipped",
            "reason": "existing_doc_url",
            "record_id": record_id,
            "doc_url": existing_url,
        }

    source_field, source_path = pick_transcript_path(row)
    if not source_path:
        return {
            "status": "skipped",
            "reason": "missing_local_transcript",
            "record_id": record_id,
        }

    transcript_text = read_text(source_path)
    curation = curation_for_row(curations, row)
    paragraphs = clean_transcript_paragraphs(transcript_text)
    agent_assisted = bool(curation.get("readable_sections"))
    readable_preview_paragraphs, readable_truncated = (
        (paragraphs, False) if agent_assisted else apply_paragraph_limit(paragraphs, args.max_readable_paragraphs)
    )
    raw_preview_paragraphs, raw_truncated = apply_paragraph_limit(paragraphs, args.max_raw_paragraphs)
    xml_content = build_doc_xml(
        row,
        source_field,
        source_path,
        transcript_text,
        creators_by_record_id,
        curation,
        max_readable_paragraphs=args.max_readable_paragraphs,
        max_raw_paragraphs=args.max_raw_paragraphs,
    )
    preview = {
        "record_id": record_id,
        "platform": infer_platform(row),
        "title": row.get("视频标题"),
        "doc_title": doc_title(row, creators_by_record_id),
        "source_transcript_path": str(source_path),
        "source_field": source_field,
        "paragraphs": len(paragraphs),
        "readable_paragraphs_included": len(readable_preview_paragraphs),
        "readable_truncated": readable_truncated,
        "raw_paragraphs_included": len(raw_preview_paragraphs),
        "raw_truncated": raw_truncated,
        "agent_assisted": agent_assisted,
        "will_update_existing": bool(existing_url and args.update_existing and not args.overwrite),
        "will_overwrite": bool(existing_url and args.overwrite),
    }
    if existing_url and args.update_existing and not args.overwrite:
        if args.dry_run:
            return {"status": "updated", "dry_run": True, "doc_url": existing_url, **preview}
        run_docs_update_overwrite(
            config,
            existing_url,
            xml_content,
            attempts=args.retry_attempts,
            base_delay=args.retry_delay_seconds,
        )
        verification = verify_published_transcript_doc(
            config,
            existing_url,
            preview["doc_title"],
        )
        return {
            "status": "updated",
            "doc_url": existing_url,
            "verified_document_id": verification["document_id"],
            "verified_revision_id": verification["revision_id"],
            **preview,
        }

    if args.dry_run:
        return {"status": "created" if not existing_url else "updated", "dry_run": True, **preview}

    data = run_docs_create(
        config,
        xml_content,
        parent_token=args.parent_token,
        parent_position=args.parent_position,
        attempts=args.retry_attempts,
        base_delay=args.retry_delay_seconds,
    )
    document = data.get("data", {}).get("document") or {}
    doc_url = document.get("url")
    if not doc_url:
        raise RuntimeError(f"docs +create returned no document url: {json.dumps(data, ensure_ascii=False)[:2000]}")
    verification = verify_published_transcript_doc(
        config,
        doc_url,
        preview["doc_title"],
        expected_document_id=document.get("document_id"),
    )
    update_video_doc_url(config, record_id, doc_url, attempts=args.retry_attempts, base_delay=args.retry_delay_seconds)
    return {
        "status": "created",
        **preview,
        "doc_url": doc_url,
        "document_id": document.get("document_id"),
        "verified_document_id": verification["document_id"],
        "verified_revision_id": verification["revision_id"],
    }


def parse_args():
    parser = argparse.ArgumentParser(description="Create Feishu docs for local video transcripts and write document URLs back to the video table.")
    parser.add_argument("--record-id", help="Only process one Feishu video record.")
    parser.add_argument(
        "--platform",
        choices=["B站", "抖音", "小红书", "YouTube", "all"],
        default="all",
        help="Filter records by platform. Default: all.",
    )
    parser.add_argument("--all", action="store_true", help="Process every matching historical video record. Without this, default is one record.")
    parser.add_argument("--max-records", type=int, help="Maximum records to process. Default: 1 unless --record-id is set.")
    parser.add_argument("--dry-run", action="store_true", help="Preview selected records without creating docs or writing Base.")
    parser.add_argument("--overwrite", action="store_true", help=f"Overwrite existing {TRANSCRIPT_FIELD} URLs. Default skips non-empty values.")
    parser.add_argument("--update-existing", action="store_true", help="Update the existing Feishu doc URL in place instead of creating a duplicate.")
    parser.add_argument("--existing-only", action="store_true", help=f"Only process records with an existing {TRANSCRIPT_FIELD} URL; never create new docs.")
    parser.add_argument("--curation-file", help="Optional JSON mapping record IDs/platform video IDs to agent-readable sections and quality notes.")
    parser.add_argument("--parent-token", help="Optional Feishu folder/wiki parent token for created docs.")
    parser.add_argument("--parent-position", help="Optional parent position such as my_library.")
    parser.add_argument("--manifest-output", help="Optional manifest output path.")
    parser.add_argument("--sleep-seconds", type=float, default=7.0, help="Seconds to wait between real document creations. Default: 7.")
    parser.add_argument("--retry-attempts", type=int, default=6, help="Retry attempts for retryable lark-cli rate-limit/write errors. Default: 6.")
    parser.add_argument("--retry-delay-seconds", type=float, default=20.0, help="Initial retry delay for retryable lark-cli errors. Default: 20.")
    parser.add_argument("--max-readable-paragraphs", type=int, help="For automatic readable drafts, include only the first N transcript paragraphs. Default: no cap.")
    parser.add_argument("--max-raw-paragraphs", type=int, help="Include only the first N paragraphs in the raw transcript section; 0 omits raw body. Default: no cap.")
    return parser.parse_args()


def main():
    args = parse_args()
    started_at = now_str()
    config = bili.load_config()
    apply_parent_destination(args, config)
    manifest_path = Path(args.manifest_output) if args.manifest_output else MANIFEST_ROOT / f"{ts_slug()}-transcript-docs.json"
    manifest = {
        "started_at": started_at,
        "ended_at": None,
        "base_name": config.get("base_name"),
        "base_token": config.get("base_token"),
        "video_table_id": config["tables"]["videos"]["table_id"],
        "field_name": TRANSCRIPT_FIELD,
        "field": None,
        "args": vars(args),
        "created": [],
        "updated": [],
        "skipped": [],
        "failed": [],
        "summary": {},
    }
    try:
        manifest["field"] = ensure_transcript_field(config, dry_run=args.dry_run)
        curations = load_curation_file(args.curation_file)
        creators_by_record_id = load_creators(config)
        rows = select_rows(load_video_rows(config), args)
        if not rows:
            manifest["skipped"].append({"status": "skipped", "reason": "no_matching_records"})
            write_json(manifest_path, manifest)
        for index, row in enumerate(rows):
            try:
                result = process_row(config, row, creators_by_record_id, curations, args)
                bucket = result.get("status") if result.get("status") in {"created", "updated", "skipped"} else "skipped"
                manifest[bucket].append(result)
                print(json.dumps(result, ensure_ascii=False))
            except Exception as exc:
                failure = {"status": "failed", "record_id": row.get("_record_id"), "error": str(exc)}
                manifest["failed"].append(failure)
                print(json.dumps(failure, ensure_ascii=False))
            write_json(manifest_path, manifest)
            if not args.dry_run and args.sleep_seconds > 0 and index < len(rows) - 1:
                time.sleep(args.sleep_seconds)
        manifest["ended_at"] = now_str()
        manifest["summary"] = {
            "created": len(manifest["created"]),
            "updated": len(manifest["updated"]),
            "skipped": len(manifest["skipped"]),
            "failed": len(manifest["failed"]),
            "manifest_path": str(manifest_path),
            "dry_run": args.dry_run,
        }
        return 1 if manifest["failed"] else 0
    finally:
        write_json(manifest_path, manifest)
        print(f"manifest: {manifest_path}")


if __name__ == "__main__":
    raise SystemExit(main())
