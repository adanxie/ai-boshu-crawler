# AI 博主内容分析层契约

## 目标

分析层采用同一套视频级内容画像和三个独立时间窗口：

| 窗口 | 任务 | 定位 |
| --- | --- | --- |
| 当天 | 每日分析 | 发现实时内容信号、新观点和率先发声者 |
| 近三个本地自然日 | 三日分析 | 确认话题扩散、跨博主跟进、升温或消退 |
| 近七个本地自然日 | 每周分析 | 确认稳定趋势、共识分歧、饱和度和内容机会 |

窗口终点不是运行任务的墙上时钟，而是当天最新成功的飞书本地同步 `ended_at`。每日窗口从该日期 `00:00:00` 开始；三日和七日窗口分别从前两个、前六个本地自然日的 `00:00:00` 开始。这样报告只讨论已经进入本地镜像的数据。

每日任务把结论称为“信号”，三日任务负责确认“新兴热点”，每周任务才判断相对稳定的趋势。三个任务独立调度、失败和重跑，但底层数据准备、视频画像、证据和存储格式保持一致。

## 数据边界

只读使用：

- `videos_readable`
- `creators_readable`
- `video_transcript_mirrors_readable`
- `video_metric_snapshots_readable`
- `video_comments_readable`

内容判断必须读取窗口内每条视频的完整纯净 `口播稿（可读版）` Markdown。标题、`内容摘要` 和 `关键要点` 不能代替正文。视频缺少有效口播稿、文件丢失或 SHA 不匹配时，整个窗口分析失败，不得静默排除该视频。

当前指标主要是采集时刻快照，只能作为当前热度辅助信号。报告不得据此声称上涨、下降、增长速度、T+3 或 T+7 表现，也不得用观察年龄不同的绝对播放量直接判断内容质量。存在 `hours_since_publish` 时必须一并解释。

评论只使用输入包提供的代表样本，用于观察用户需求、疑问和争议；不得把代表评论数量冒充完整评论总量。

## 确定性入口

```powershell
# 生成窗口输入包；定时任务不得使用 --allow-stale-sync
python .\prepare_creator_analysis.py prepare --window daily
python .\prepare_creator_analysis.py prepare --window three-day
python .\prepare_creator_analysis.py prepare --window weekly

# AI 写入缺失画像后校验
python .\prepare_creator_analysis.py validate-profiles --packet <packet-path>

# AI 写入报告后校验全部样本是否出现
python .\prepare_creator_analysis.py validate-report --packet <packet-path> --report <report-path>
```

准备程序必须验证最新同步 pipeline 成功、属于当天且距离分析准备不超过 180 分钟，并验证窗口内视频口播稿状态、文件存在性和 SHA。失败时返回非零状态并打印真实错误。这个限制会阻止 18:00 任务误用当天凌晨或更早的旧同步结果。

## 视频级内容画像

每条视频按 `video_record_id + transcript_sha256` 只分析一次。画像路径：

```text
outputs/creator-analysis/video-profiles/<video_record_id>/<transcript_sha256>.json
```

必需结构：

```json
{
  "schema_version": "creator-video-profile/v1",
  "video_record_id": "recv...",
  "transcript_sha256": "...",
  "analyzed_at": "YYYY-MM-DD HH:MM:SS",
  "synopsis": "用自己的话准确概括这条视频",
  "primary_topics": ["主话题"],
  "secondary_topics": ["次级话题"],
  "core_claims": [
    {
      "claim": "视频提出的核心判断",
      "evidence_quotes": ["口播稿中的短证据片段"]
    }
  ],
  "mentioned_entities": ["产品、模型、公司、人物或事件"],
  "target_audience": ["目标人群"],
  "audience_problems": ["要解决的问题"],
  "stance": "作者的明确立场；没有则写中性或未表达",
  "novelty_signals": ["相对窗口内其他内容可能新颖的角度"]
}
```

`core_claims` 必须有来自正文的短证据片段。不要把推断写成作者原话；推断只能出现在窗口报告中，并明确标注为分析判断。正文 SHA 变化后必须生成新画像，不能覆盖或复用旧 SHA 画像。

## 文件布局

```text
outputs/creator-analysis/
├── input-packets/
│   ├── daily/
│   ├── three-day/
│   └── weekly/
├── video-profiles/<video_record_id>/<transcript_sha256>.json
└── reports/
    ├── daily/YYYY-MM-DD-daily.md
    ├── three-day/YYYY-MM-DD-three-day.md
    └── weekly/YYYY-MM-DD-weekly.md
```

每份报告必须包含窗口内全部 `video_record_id` 的样本清单，保证任何结论都能回到视频、口播稿、内容画像和源链接。

## 定时关系

| 时间 | Codex 自动化 |
| --- | --- |
| 每日 16:00 | 更新三平台博主数据并写入飞书 |
| 每日 17:00 | 只运行 `python .\run_feishu_local_sync.py` |
| 每日 18:00 | 调用 `creator-daily-analysis` |
| 每三天 18:30 | 调用 `creator-three-day-analysis` |
| 每周日 19:00 | 调用 `creator-weekly-analysis` |

分析任务不得自行运行同步程序补救。17:00 同步没有在当天成功时，18:00 之后的分析应明确失败，等待上游恢复或人工重跑。
