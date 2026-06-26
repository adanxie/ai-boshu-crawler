# AI博主爬取项目总览

最后更新：2026-06-22

## 项目定位

本项目是一个本地运行的 AI 创作者内容采集与整理工作台。它围绕飞书 Base 里的博主表和视频表，抓取 B 站与抖音博主的最新视频，落本地素材，生成或补全文案、评论、指标快照，再把可检索的结构化信息写回飞书。

核心定位不是单纯下载视频，而是把“博主 -> 视频 -> 本地素材 -> 文案/评论/摘要 -> 飞书记录/飞书文档”串成后续选题、拆稿和内容生产可继续使用的数据流。

## 核心数据流

1. 飞书 Base 的 `博主` 表维护创作者来源、主页、平台标记和是否持续跟踪。
2. 下载入口读取博主表，发现各平台最新视频。
3. 本地保存媒体、元数据、封面、描述、评论、转写结果和 manifest。
4. 后处理脚本优先复用字幕，否则抽音频并调用 Whisper 转写。
5. 同步脚本把视频记录、评论洞察、指标快照、摘要字段或飞书文档链接写回 Base。

典型产物流向：

```text
飞书博主表
  -> download_bili_following_latest.py / download_douyin_latest.py
  -> downloads/videos 或 downloads/douyin
  -> postprocess_bili_videos.py / enrich_douyin_feishu.py / publish_transcript_docs_to_feishu.py
  -> 飞书视频表、视频评论表、视频数据快照表、爬取任务日志表、飞书文档
```

## 飞书 Base 配置

配置文件是根目录 `feishu-base-config.json`，示例文件是 `feishu-base-config.example.json`。配置负责告诉脚本使用哪个 Base、哪个 lark-cli profile、以及各业务表的 table_id。认证值只应留在本地配置里，不要打印、提交或复制到文档/日志中。

当前配置包含这些表：

| 配置键 | 表名 | table_id | 主要职责 |
| --- | --- | --- | --- |
| `creators` | `博主` | `tbl2jrBtAUafKKAk` | 创作者主数据；B 站 MID、主页、持续跟踪、抖音主页、SecUID、平台标记 |
| `videos` | `视频` | `tblqopduciJ1pCyr` | 视频主记录；平台 ID、链接、文件路径、转写状态、评论状态、摘要和文档链接 |
| `video_metric_snapshots` | `视频数据快照` | `tblr76TwYQmU6uAt` | 播放、点赞、收藏、评论等指标快照 |
| `crawl_task_logs` | `爬取任务日志` | `tblh8BiGzK6T8ItG` | 每次采集/后处理/同步任务的摘要和 manifest 路径 |
| `video_comments` | `视频评论` | `tblSisSyg5TV8uK6` | B 站代表评论明细，完整评论仍保存在本地 JSONL |
| `default` | `数据表` | `tbldILLDTafQRPoE` | 旧默认表配置，当前核心流程主要使用上面几个业务表 |

脚本通过 `lark-cli` 写 Base，临时 JSON payload 放在 `.tmp-lark/`，运行后一般会清理。

## 本地目录结构

| 路径 | 用途 |
| --- | --- |
| `downloads/videos/<B站MID>/<BVID>/` | B 站视频、`<BVID>.info.json`、封面、描述、评论文件、后处理结果 |
| `downloads/videos/<MID>/<BVID>/postprocess/` | B 站 `speech-raw.txt`、`speech-clean.txt`、`summary.md`、`postprocess-manifest.json` |
| `downloads/douyin/<creator_key>/<aweme_id>/` | 抖音视频、`metadata.json`、`manifest.json`、封面、描述和转写目录 |
| `downloads/douyin/<creator_key>/<aweme_id>/transcript/` | 抖音音频、ASR 输出、`speech-raw.txt`、`speech-clean.txt` |
| `downloads/comments/<BVID>/` | B 站评论 JSONL 和批量评论结果 |
| `downloads/douyin-comments/` | 抖音评论探索/试验产物，目前不是稳定全量评论管线 |
| `downloads/manifests/` | 所有长任务的汇总 manifest，是排错和复盘的第一入口 |
| `.agents/skills/` | 项目本地 Codex skills，包括 B 站日更、B 站关注列表、B 站评论、抖音评论等 |
| `.tmp-lark/` | lark-cli 写入 Base/Docs 的临时 payload 目录 |

## B 站流程

### 入口脚本

`download_bili_following_latest.py` 是 B 站批量调度器。它不是底层媒体下载器本身，而是负责从飞书读博主、列最新视频、去重、调用 B 站下载后端、归一化本地目录、写视频表/快照表/任务日志/manifest。

### 读取的飞书字段

从 `博主` 表读取：

- `博主名称`
- `B站MID`
- `主页链接`
- `是否持续跟踪`

从 `视频` 表读取：

- `BVID` 用于去重，避免重复下载和重复写视频记录。

### 写入的飞书字段和表

写 `视频` 表字段包括：

- 基础信息：`视频标题`、`平台`、`平台视频ID`、`BVID`、`AID`、`视频链接`、`关联博主`、`发布时间`、`时长秒`
- 本地路径：`视频文件路径`、`元数据文件路径`、`视频文案路径`、`封面文件路径`、`评论文件路径`
- 状态：`视频下载状态`、`音频状态`、`转写状态`、`评论抓取状态`、`已抓评论数`、`最近采集时间`

写 `视频数据快照` 表字段包括：

- `关联视频`、`快照时间`、`播放量`、`点赞量`、`投币数`、`收藏数`、`分享数`、`评论数`、`弹幕数`、`粉丝数快照`、`备注`

写 `爬取任务日志` 表字段包括：

- `任务名称`、`开始时间`、`结束时间`、`任务类型`、`状态`、`目标范围`、`成功数量`、`失败数量`、`错误摘要`、`日志文件路径`

### 常用命令

```powershell
# 日常总入口里的 B 站部分
python .\download_all_platform_latest.py --platform bili --bili-only-today

# 单独抓 B 站关注博主最新视频
python .\download_bili_following_latest.py --videos-per-creator 3 --only-today

# 限制范围做烟测
python .\download_bili_following_latest.py --videos-per-creator 1 --max-creators 1 --max-total-videos 1

# 只补已有视频的本地 artifacts、评论和快照
python .\download_bili_following_latest.py --enrich-existing --max-existing-videos 5

# 跳过评论抓取
python .\download_bili_following_latest.py --videos-per-creator 3 --skip-comments
```

### 后处理和转写

`postprocess_bili_videos.py` 对 `视频` 表记录做后处理。它默认优先查找下载目录里的字幕文件；如果可用，就直接生成 `speech-raw.txt`、`speech-clean.txt` 和 `summary.md`，不跑 Whisper。没有字幕时才抽音频并调用 Whisper。

默认模型参数：

- `--model large-v3-turbo`
- `--device cuda`
- `--max-duration-seconds 3600`

常用命令：

```powershell
# 处理最新一次 B 站下载 manifest 中的视频
python .\postprocess_bili_videos.py --latest-download-manifest

# 只处理一个 BVID
python .\postprocess_bili_videos.py --bvid BVxxxxxxxxxx

# 预览，不写回飞书
python .\postprocess_bili_videos.py --latest-download-manifest --dry-run

# 强制跑 ASR，不使用源字幕
python .\postprocess_bili_videos.py --bvid BVxxxxxxxxxx --ignore-source-subtitles --force-asr
```

## B 站评论流程

`sync_bilibili_comments_to_feishu.py` 读取 `视频` 表中的 B 站记录，调用 `.agents/skills/bilibili-comments/scripts/fetch_comments.mjs` 抓评论，完整 JSONL 保存在本地，代表性评论写入 `视频评论` 表，并把洞察字段回填到 `视频` 表。

写入 `视频评论` 表的核心字段：

- `评论ID`、`关联视频`、`BVID`
- `评论层级`、`父评论ID`、`根评论ID`
- `评论内容`、`用户昵称`、`用户ID`、`用户性别`、`用户签名`、`头像链接`
- `点赞数`、`回复数`、`评论时间`、`采集时间`
- `是否高价值`、`评论标签`、`评论洞察备注`

回填 `视频` 表的洞察字段：

- `高赞评论摘要`
- `用户痛点`
- `评论里的争议点`
- `可延展选题`
- `代表评论`
- `评论采集时间`
- `评论明细入表数`
- `评论存储策略`

常用命令：

```powershell
# 对最新下载 manifest 中的视频同步评论
python .\sync_bilibili_comments_to_feishu.py --latest-download-manifest

# 单个 BVID
python .\sync_bilibili_comments_to_feishu.py --bvid BVxxxxxxxxxx

# 烟测：只抓少量一级评论，不抓回复，不写飞书
python .\sync_bilibili_comments_to_feishu.py --bvid BVxxxxxxxxxx --max-root 5 --no-replies --dry-run

# 限制写入评论明细数量，完整 JSONL 仍会保存在本地
python .\sync_bilibili_comments_to_feishu.py --latest-download-manifest --max-comment-table-rows 30
```

## 抖音流程

### 入口脚本

`download_douyin_latest.py` 是抖音下载入口。它可以从本地 `douyin-creators.json` 读取创作者，也可以通过 `--from-feishu` 从飞书 `博主` 表读取抖音字段。脚本使用本地 CDP bridge 打开抖音页面，解析主页上的 `/video/<aweme_id>` 卡片，再进入视频页下载媒体、封面、描述、元数据，并可选调用 Whisper 转写。

抖音本地下载默认输出到：

```text
downloads/douyin/<creator_key>/<aweme_id>/
```

每个视频目录通常包含：

- 视频文件
- `cover.jpg`
- `video-description.txt`
- `metadata.json`
- `manifest.json`
- `transcript/` 下的音频和清洗文案

### 从飞书读取的字段

`download_douyin_latest.py --from-feishu` 要求 `博主` 表具备：

- `博主名称`
- `抖音主页链接`
- `抖音SecUID`
- `抖音持续跟踪`

同时会读取：

- `B站MID`
- `主页链接`
- `平台`

默认行为里，带 `--skip-bili-linked-creators` 时会跳过已有 `B站MID` 的创作者，以减少跨平台重复和对 B 站主流程的影响。

### 同步到飞书

`sync_douyin_to_feishu.py` 读取最新或指定的 `*-douyin-latest-download.json`，把下载成功的抖音视频写入飞书。

它会确保 `博主` 表有抖音扩展字段：

- `平台`
- `抖音SecUID`
- `抖音主页链接`
- `抖音持续跟踪`

它会确保 `视频` 表有抖音/跨平台去重字段：

- `平台`
- `平台视频ID`
- `内容去重状态`
- `内容去重说明`

写视频表时使用字段包括：

- `视频标题`、`平台`、`平台视频ID`、`视频链接`、`关联博主`
- `发布时间`、`时长秒`
- `视频文件路径`、`元数据文件路径`、`视频文案路径`、`封面文件路径`
- `音频文件路径`、`原始文案路径`、`清洗文案路径`
- `视频下载状态`、`音频状态`、`转写状态`
- `内容去重状态`、`内容去重说明`

### 补全和评论当前状态

`enrich_douyin_feishu.py` 从已入库抖音视频的 `元数据文件路径` 与 `清洗文案路径` 读取本地 artifact，回填：

- `内容摘要`
- `关键要点`
- `高赞评论摘要`
- `用户痛点`
- `评论里的争议点`
- `可延展选题`
- `代表评论`
- `评论采集时间`
- `评论文件路径`
- `最近采集时间`

当前抖音评论并不是全量评论抓取。补全脚本目前从 `metadata.json` 里的页面正文片段提取可见评论，写 `comments-visible.json`，并标记来源为 `douyin_page_body_excerpt`、`complete: false`。`downloads/douyin-comments/` 里有抖音评论探索产物，但还不是像 B 站评论同步那样稳定的全量管线。

常用命令：

```powershell
# 抖音本地 dry-run：只解析候选视频，不下载
python .\download_douyin_latest.py --from-feishu --videos-per-creator 1 --dry-run

# 从飞书读取抖音博主，下载最新视频并转写
python .\download_douyin_latest.py --from-feishu --videos-per-creator 1 --transcribe

# 下载后同步到飞书，先 dry-run 看写入计划
python .\sync_douyin_to_feishu.py --dry-run

# 指定 manifest 同步
python .\sync_douyin_to_feishu.py --manifest .\downloads\manifests\YYYYMMDD-HHMMSS-douyin-latest-download.json

# 抖音补全 dry-run
python .\enrich_douyin_feishu.py --dry-run

# 只补一个 aweme_id
python .\enrich_douyin_feishu.py --aweme-id 7649032724493192486
```

## 跨平台总入口

`download_all_platform_latest.py` 是总调度入口，负责按平台运行子步骤，并在 `downloads/manifests/` 写 `*-all-platform-latest.json` 汇总 manifest。

默认参数：

- `--platform all`
- B 站：`--bili-videos-per-creator 3`、`--bili-retries 1`
- 抖音：`--douyin-videos-per-creator 1`、`--douyin-transcribe true`、`--douyin-device cuda`、`--douyin-cdp-port 9333`、`--douyin-enrich true`

常用命令：

```powershell
# 全平台日常入口
python .\download_all_platform_latest.py --platform all --bili-only-today

# 总入口 dry-run：B 站只做本地摘要估算，抖音只解析候选，不写飞书
python .\download_all_platform_latest.py --platform all --dry-run

# 只跑抖音，并限制一个创作者
python .\download_all_platform_latest.py --platform douyin --douyin-max-creators 1

# 只跑 B 站，并跳过评论
python .\download_all_platform_latest.py --platform bili --bili-only-today --bili-skip-comments
```

## 视频口播稿文档化

`publish_transcript_docs_to_feishu.py` 从 `视频` 表读取本地文案路径和摘要字段，为视频生成或更新飞书文档，并把文档 URL 写回视频表的文档链接字段。它支持按平台、单条 record、批量、dry-run、更新已有文档和 curation 文件增强。

常用命令：

```powershell
# 预览，不创建文档、不写 Base
python .\publish_transcript_docs_to_feishu.py --dry-run

# 只处理抖音，最多 3 条
python .\publish_transcript_docs_to_feishu.py --platform 抖音 --max-records 3

# 更新已有文档而不是创建重复文档
python .\publish_transcript_docs_to_feishu.py --existing-only --update-existing
```

这块仍在改进中：文档可读性依赖清洗文案质量、`内容摘要`/`关键要点` 是否已经补全，以及是否提供人工/Agent curation 文件。

## 已知限制

- 抖音页面抓取依赖浏览器状态和页面结构，可能被登录、验证码、风控、页面改版影响。
- 抖音评论目前不是全量稳定管线，`enrich_douyin_feishu.py` 只从页面正文片段提取可见评论。
- B 站评论抓取可能遇到 412、频控或登录态问题；完整 JSONL 在本地，飞书默认只写代表评论。
- ASR 质量依赖 Whisper 模型、音频质量和 CUDA/CPU 环境；长视频默认超过 3600 秒会被标记为无需转写，除非显式放开。
- `download_all_platform_latest.py --dry-run` 对 B 站不远程列视频，只做本地已有 creator/existing BVID 摘要；真实 B 站采集仍由 `download_bili_following_latest.py` 执行。
- 飞书文档化仍在持续改进，尤其是从原始 ASR 到可读口播稿的重写和排版质量。

## 安全和维护注意事项

- 不要打印、提交或持久化 cookie、浏览器登录数据、lark-cli token、飞书认证值。
- `feishu-base-config.json` 是本机配置；示例文件可以提交，真实配置应保留本地。
- 批量写飞书前先用 `--dry-run` 或 `--max-*` 参数做小范围验证。
- 不要为了抖音功能随意改 B 站主流程；抖音下载、同步、补全已经有独立脚本和独立输出目录。
- 长任务失败时先看 `downloads/manifests/` 对应 manifest，再看具体视频目录里的 `manifest.json`、`metadata.json`、评论 JSONL 或 `postprocess-manifest.json`。
- 如果需要跳过某个已知失败 BVID，优先通过飞书 `视频` 表已有记录和状态控制后续去重，而不是删除本地逻辑。
- `.tmp-lark/` 只应存临时 payload；如果任务异常中断，可检查后再清理。

## 新线程和任务分配约定

当前主线程偏沟通、澄清和任务分配；涉及具体实现、长时间下载、批量飞书写入、评论全量化、文档化改造等工作，建议按系统边界拆成独立线程或独立任务：

- B 站下载/后处理问题单独处理。
- B 站评论同步问题单独处理。
- 抖音下载和 CDP/登录问题单独处理。
- 抖音飞书同步/补全单独处理。
- 视频口播稿文档化和可读性改造单独处理。

拆分时应在任务说明里带上目标脚本、是否允许写飞书、是否允许长下载、预期 manifest 路径和验收口径。

## 本次总览基于的真实文件

本文件依据以下项目文件梳理：

- `feishu-base-config.json`
- `download_bili_following_latest.py`
- `postprocess_bili_videos.py`
- `sync_bilibili_comments_to_feishu.py`
- `download_douyin_latest.py`
- `sync_douyin_to_feishu.py`
- `enrich_douyin_feishu.py`
- `download_all_platform_latest.py`
- `publish_transcript_docs_to_feishu.py`
- `README.md`
- 当前目录下的 `downloads/` 和 `.agents/skills/` 结构
