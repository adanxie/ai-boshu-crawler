# 飞书 Base 本地 SQLite 数据库说明

## 用途与位置

本数据库是飞书 Base 中 `博主`、`视频`、`收藏`、`视频评论`、`视频数据快照` 五张表的本地增量存档。`内容作品` 尚未完成，`爬取任务日志` 不是当前分析看板的数据依赖，两者暂不进入本地镜像：

- 数据库：`downloads/feishu-base/feishu-base.sqlite3`
- 每日同步唯一入口：`run_feishu_local_sync.py`
- 同步程序：`sync_feishu_base_to_local.py`
- 口播稿可读版提取：`sync_feishu_transcript_docs_to_local.py`
- 运行记录：`downloads/manifests/*-feishu-local-sync.json`
- 统一管线记录：`downloads/manifests/*-feishu-local-pipeline.json`
- 时间文本统一为本机时区的 `YYYY-MM-DD HH:MM:SS`

新的 AI/分析任务应优先查询下文的 `*_readable` 视图。原始表是无损存档层，只在视图没有需要的字段时查询 `fields_json`。

## 层次和写入边界

| 层次 | 对象 | 用途 | 是否允许业务任务写入 |
| --- | --- | --- | --- |
| 原始镜像表 | `creators`, `videos`, `favorites`, `video_comments`, `video_metric_snapshots` | 保留飞书完整字段 JSON 和同步元数据 | 否，只由同步程序更新 |
| AI 可读视图 | `creators_readable`, `videos_readable`, `favorites_readable`, `video_comments_readable`, `video_metric_snapshots_readable` | 把常用中文字段展平为稳定英文列 | 否，SQLite 视图为只读派生层 |
| 口播稿分析语料 | `video_transcript_mirrors` / `video_transcript_mirrors_readable` | 保存飞书文档版本、纯净可读版 Markdown 路径、哈希和同步状态 | 否，只由口播稿提取程序更新 |
| 同步状态 | `sync_state` | 保存每张表的飞书最后修改时间游标 | 否 |
| 同步历史 | `sync_runs` | 保存成功运行摘要和 manifest 路径 | 否 |

`*_readable` 视图每次执行同步程序时都会按代码中的最新定义重建，无需单独迁移。请不要在数据库里手工改视图；需要新列时修改 `sync_feishu_base_to_local.py` 并增加测试。

## 原始表公共列

| 列 | 含义 |
| --- | --- |
| `record_id` | 飞书 Base 记录 ID，本地主键 |
| `fields_json` | 该记录的完整飞书字段 JSON |
| `payload_hash` | `fields_json` 的 SHA-256，用于幂等更新判定 |
| `modified_at` | 飞书系统字段 `最后修改时间` |
| `first_seen_at` | 该记录首次进入本地库的时间 |
| `last_synced_at` | 该记录最近被同步程序读取并 upsert 的时间 |

## 可读视图

所有视图都保留 `record_id`、`feishu_modified_at`、`first_seen_at`、`last_synced_at` 和 `fields_json`。飞书多选字段同时提供便捷单值列（例如 `platform`）和完整 JSON 列（例如 `platforms_json`）；关联字段同时提供首个关联 ID 和完整关联 JSON。

### `creators_readable`

主要列：`creator_name`、`platform`、`platform_user_id`、`homepage_url`、`is_tracking`、`follower_count`、`follower_count_display`、`xhs_likes_and_favorites_count`、`video_collection_strategy`、`cross_platform_identity`、`category_tags_json`、`sources_json`、`notes`、`last_collected_at`、`related_videos_json`、`related_video_count`。

### `videos_readable`

主要列：`video_title`、`platform`、`platform_video_id`、`video_url`、`creator_record_id`、`published_at`、`duration_seconds`、`content_summary`、`key_points`、`high_like_comment_summary`、`user_pain_points`、`comment_controversies`、`expandable_topics`、`representative_comments`、`transcript_document_url`、`cleaned_transcript_path`、`transcript_status`、`video_download_status`、`comment_fetch_status`、`fetched_comment_count`、`related_metric_snapshots_json`、`related_metric_snapshot_count`。

该视图是内容分析和 HTML 看板的主入口。`transcript_document_url` 是飞书文档的权威来源链接；`cleaned_transcript_path` 是下载视频后生成的旧本地清洗稿，不是后续分析语料。分析任务应通过 `record_id` / `platform_video_id` 关联 `video_transcript_mirrors_readable`，只读取其纯净可读版 Markdown。

### `video_transcript_mirrors_readable`

主要列：`video_record_id`、`document_url`、`document_id`、`revision_id`、`local_markdown_path`、`content_scope`、`extractor_version`、`content_sha256`、`content_bytes`、`source_content_sha256`、`source_content_bytes`、`sync_status`、`error_message`、`checked_at`、`mirrored_at`、`source_video_modified_at`。

远端飞书文档仍是权威来源和完整的人类阅读版。本地 Markdown 只提取唯一的 `口播稿（可读版）` 章节，保留文档标题、口播稿主标题、小节标题和正文；不保存基本信息、内容摘要、关键要点、智能体说明、来源说明或原始 ASR。`content_scope` 必须为 `readable_transcript`，当前 `extractor_version` 为 `1`。

提取程序以飞书文档 `revision_id` 判断源文档是否变化，同时每次校验本地文件的 SHA-256 和字节数。即使 revision 没变，本地文件被手工修改、丢失或提取器版本落后时也会重新读取并生成。可读版章节缺失、重复或为空时直接报错；单条文档失败时保留上一份成功语料并把状态标为 `error`。

### `favorites_readable`

主要列：`favorite_name`、`platform`、`content_type`、`favorite_url`、`is_enabled`、`extraction_batch_size`、`extraction_status`、`extracted_count`、`new_pending_download_count`、`last_extracted_at`、`extraction_manifest_path`、`error_message`、`notes`、`related_videos_json`、`related_video_count`。

### `video_comments_readable`

主要列：`comment_id`、`platform`、`platform_video_id`、`video_record_id`、`comment_text`、`user_id`、`user_name`、`user_gender`、`user_signature`、`avatar_url`、`comment_level`、`root_comment_id`、`parent_comment_id`、`commented_at`、`like_count`、`reply_count`、`is_high_value`、`comment_tags_json`、`insight_notes`、`collected_at`。

### `video_metric_snapshots_readable`

主要列：`snapshot_key`、`video_record_id`、`content_work_record_id`、`platform`、`video_title`、`checkpoint`、`snapshot_at`、`target_snapshot_at`、`hours_since_publish`、`collection_delay_minutes`、`view_count`、`like_count`、`comment_count`、`favorite_count`、`share_count`、`coin_count`、`danmaku_count`、`follower_count_snapshot`、`data_source`、`notes`。

## 查询示例

```sql
-- 最新 20 条高价值评论
SELECT platform, platform_video_id, user_name, comment_text, like_count, commented_at
FROM video_comments_readable
WHERE is_high_value = 1
ORDER BY commented_at DESC
LIMIT 20;

-- 最近发布且已有飞书口播稿本地镜像的视频
SELECT v.record_id, v.platform, v.video_title, v.published_at,
       v.content_summary, v.key_points, m.local_markdown_path, m.revision_id
FROM videos_readable v
JOIN video_transcript_mirrors_readable m ON m.video_record_id = v.record_id
WHERE m.sync_status = 'ok'
  AND m.content_scope = 'readable_transcript'
ORDER BY published_at DESC
LIMIT 20;

-- 各平台评论数与高价值评论数
SELECT platform,
       COUNT(*) AS comment_count,
       SUM(CASE WHEN is_high_value = 1 THEN 1 ELSE 0 END) AS high_value_count
FROM video_comments_readable
GROUP BY platform;

-- 某个视频的快照时间序列
SELECT snapshot_at, checkpoint, view_count, like_count, comment_count, favorite_count
FROM video_metric_snapshots_readable
WHERE video_record_id = :video_record_id
ORDER BY snapshot_at;

-- 需要视图未展开的新字段时，再读原始 JSON
SELECT record_id, json_extract(fields_json, '$.\"\u65b0字段\"') AS new_field
FROM creators;
```

PowerShell 可直接用本机 `sqlite3` 查询：

```powershell
sqlite3 -header -column .\downloads\feishu-base\feishu-base.sqlite3 `
  "SELECT platform, COUNT(*) AS count FROM video_comments_readable GROUP BY platform;"
```

Python 必须使用参数化 SQL，并在只读分析场景用 SQLite URI 只读打开：

```python
import sqlite3

connection = sqlite3.connect(
    "file:downloads/feishu-base/feishu-base.sqlite3?mode=ro",
    uri=True,
)
rows = connection.execute(
    """
    SELECT comment_text, like_count
    FROM video_comments_readable
    WHERE platform_video_id = ?
    ORDER BY like_count DESC
    LIMIT ?
    """,
    ("BV1...", 20),
).fetchall()
```

## 同步飞书口播稿可读版

Base 的 `视频口播稿` 字段只保存飞书 Docx 链接。先同步五张 Base 表，再读取链接对应的文档，只把 `口播稿（可读版）` 以 Markdown 保存到 `downloads/feishu-docs/<video_record_id>/revisions/`。文件名包含飞书版本、提取器版本和纯净内容哈希：

```powershell
# 每日同步固定入口：Base 成功后才会同步纯净口播稿
python .\run_feishu_local_sync.py

# 仅在单独排错或人工回填时直接运行口播稿阶段
python .\sync_feishu_transcript_docs_to_local.py

# 小批量验证
python .\sync_feishu_transcript_docs_to_local.py --max-records 3

# 忽略已存 revision，强制重新读取并提取可读版
python .\sync_feishu_transcript_docs_to_local.py --force
```

每次运行都会生成 `downloads/manifests/*-feishu-transcript-mirror.json`。已有语料先用轻量目录读取检查 `revision_id`，并校验本地文件哈希。只有版本变化、文件异常或提取器升级时才重新拉取完整源文档。飞书读取请求会主动节流；只对服务端明确标记 `retryable=true` 的错误执行有限退避，并在终端输出每次重试。重试耗尽仍返回非零状态，不会吞错。文档链接被清空时只把状态标为 `orphaned`，不会自动删除本地文件。过往生成的完整文档文件不再被数据库引用，但迁移不会擅自删除它们。

`run_feishu_local_sync.py` 还会检查两个子程序的退出码和本次新 manifest 的 `status`。任一阶段失败都不会运行下一阶段，并生成状态为 `failed` 的 `*-feishu-local-pipeline.json`。整条管线有跨平台进程锁，拒绝重叠执行。

## 内容分析层

每日、三日、每周内容分析以 `CREATOR_ANALYSIS.md` 为唯一契约。三个 Codex 任务共用 `prepare_creator_analysis.py` 生成的确定性输入包和按口播稿 SHA 缓存的视频级内容画像，但分别调用项目内 `creator-daily-analysis`、`creator-three-day-analysis`、`creator-weekly-analysis` skill。AI 写入结构化报告 JSON，`render_creator_analysis_report.py` 统一生成独立离线 HTML 最终报告。分析只读本地镜像，不向 SQLite 视图或飞书写回。

```powershell
python .\prepare_creator_analysis.py prepare --window daily
python .\prepare_creator_analysis.py prepare --window three-day
python .\prepare_creator_analysis.py prepare --window weekly
```

准备程序以当天最新成功的 `*-feishu-local-pipeline.json` 为数据截止点，验证窗口内每条视频都存在 `readable_transcript/v1` 纯净口播稿且本地 SHA 正确。任何样本不完整都返回非零状态，不允许分析任务静默漏掉。

## 旧内容情报看板

`generate_creator_insight_dashboard.py` 只读查询本地 SQLite 的 `videos_readable`、
`creators_readable`、`video_comments_readable` 和 `video_metric_snapshots_readable`，
将最近 7 天的视频归纳为选题共振、可执行动作、数据表现、观众信号和值得带走的观点/工具。
它不会读取半成品的 `内容作品`，也不会读取 `爬取任务日志`。

**这是旧的独立展示工具，不属于飞书本地同步管线，也不是当前每日/三日/每周分析入口。** 如需使用只能人工按需执行；任何 Codex 同步或分析自动化都不得调用它。

```powershell
# 使用数据库中最新一条视频的发布日期作为窗口终点
python .\generate_creator_insight_dashboard.py

# 指定最近天数和输出位置
python .\generate_creator_insight_dashboard.py `
  --days 7 `
  --output .\outputs\creator-insight-dashboard.html
```

默认输出为 `outputs/creator-insight-dashboard.html`。HTML 已内嵌数据、样式和交互，
生成后可直接离线打开。它的运行成败不得影响或改变飞书本地同步的成功状态。

## 数据语义与限制

- 本库是每日增量存档，不是业务写入源；需要改飞书数据时仍应通过现有飞书写入流程。
- 五张表的增量游标来自飞书 `最后修改时间`，并保留 2 分钟重叠窗口；重叠记录会幂等 upsert。
- 只有第一次初始化或人工执行 `--full` 才会全量读取；每日任务不全表扫描。
- 为了保留历史，飞书中已删除的记录不会自动从本库删除，因此本库不是严格的当前状态镜像。
- `platform`、`content_type`、`checkpoint` 等便捷列取飞书多选字段的第一个值；需要完整多选值时使用对应的 `*_json` 列。
- `video_record_id`、`content_work_record_id` 取关联字段的第一个记录 ID；需要全部关联时使用 `related_videos_json` 或 `related_content_works_json`。
- 旧记录可能没有新字段，视图中对应列会是 `NULL`，这是数据缺失的真实表达，不应用默认值掩盖。
- 查询结果的数量以运行时数据库为准，不要把文档中的示例当成当前记录数。

## 运行与排错

```powershell
# 每日增量同步（Codex 自动化唯一允许调用的命令）
python .\run_feishu_local_sync.py

# 以下是单阶段排错命令，不是每日自动化入口
python .\sync_feishu_base_to_local.py
python .\sync_feishu_transcript_docs_to_local.py

# 查看视图定义
sqlite3 .\downloads\feishu-base\feishu-base.sqlite3 ".schema video_comments_readable"

# 查看各表游标
sqlite3 -header -column .\downloads\feishu-base\feishu-base.sqlite3 `
  "SELECT table_key, cursor_modified_at, updated_at FROM sync_state ORDER BY table_key;"

# 查看最近成功同步
sqlite3 -header -column .\downloads\feishu-base\feishu-base.sqlite3 `
  "SELECT started_at, ended_at, status, mode, summary_json FROM sync_runs ORDER BY started_at DESC LIMIT 10;"
```

失败时先查看最新的 `downloads/manifests/*-feishu-local-pipeline.json`，再沿其 `stages[].manifest_path` 查看对应子 manifest。任一飞书表读取失败时，五张本地表和增量游标都不应部分推进。
