# MCS 评测框架

> 评测入口文档。各评测类型的详细说明见各自的 README。

## MCS v0.3.0 冻结评测

| 数据集 | 题目覆盖 | 主要结果 | 逐题结果 |
|---|---|---|---|
| [LoCoMo](locomo/reports/full-official-v030-state-1540-20261228.md) | 1,540 道非对抗题和 446 道对抗题 | 严格语义评分 87.76%，非对抗题二分类 90.19% | [CSV](locomo/reports/v030-scores-20261228.csv) |
| [MultiHop-RAG](multihop_rag/reports/full_v030_state_20261228.md) | 2,255 道有答案题和 301 道无答案题 | 原文片段 Hits@10 为 93.79%，无答案题拒答或纠正前提占 81.40% | [CSV](multihop_rag/reports/v030-scores-20261228.csv) |

## BEAM 100K 与 500K 全量评测

[中文对比报告](beam/reports/beam-100k-500k-20261229.md) · [English report](beam/reports/beam-100k-500k-20261229.en.md)

| 档位 | 对话 / 题数 | 平均评分 | 逐题数据 |
|---|---:|---:|---|
| [100K](beam/reports/beam-100k-state-20261229.md) | 20 / 400 | 79.62% | [CSV](beam/reports/beam-100k-state-scores-20261229.csv) |
| 500K | 35 / 700 | 77.89% | [CSV](beam/reports/beam-500k-state-scores-20261229.csv) |

## 跨语料配对报告

[已读区间与摘录归属](reports/read-coverage-20261227.md) · [逐题指标与调用统计](reports/read-coverage-20261227.csv)

[末轮复核对比](reports/review-20261227.md) · [逐题指标](reports/review-pairs-20261227.csv) · [BEAM 六组对比](beam/reports/beam-paired-20261227.md)

## 目录结构

```
bench/
├── beam/                   # 长会话、分层摘要与规则对照
├── reports/                # 跨数据集配对结果
├── multihop_rag/           # MultiHop-RAG 检索评测
│   ├── config/             # 配置文件
│   ├── data/               # 数据文件（不提交）
│   ├── scripts/            # 启动脚本（多数无命令行参数；agent_build.py / agent_eval.py 等带冒烟/放量参数）
│   ├── reports/            # 测试报告
│   └── README.md           # 评测详细说明
├── golden_cage/            # 《黄金笼》纯 agent 评测（结构同 multihop_rag）
├── locomo/                 # LoCoMo 对话记忆评测（双轨事件 + QA-judge + session Recall）
├── plugins/                # bench 专用插件（如 doc_rerank）
├── tests/                  # 评测脚手架单测（python -m pytest bench/tests -q）
└── README.md               # 本文档
```

## 评测类型

### [黄金笼（纯 agent）](golden_cage/README.md)

中文小说《黄金笼》前 7 章的场景级多跳检索评测（141 场景 + 150 QA，MultiHop-RAG 格式）。
**建图与查询都走 agent 路线**：ReAct agent 逐场景决策写入（learn 底层复用 MCS 写管线 +
守门，场景原文钉死保真）、agent 导航检索（封闭语料口径），文档级指标与 multihop_rag 同口径。

### [MultiHop-RAG](multihop_rag/README.md)

文档级多跳检索评测。一次建图、多 query，指标为 Hit@k / MAP@k / MRR@k。

关键特性：
- **相关性重排默认开**（recall@10 从 ~0.16 → ~0.73）
- **关键词召回是检索主力**（原生 `Graph.search` 的 BM25 关键词排序），分层种子图导航目前边际贡献有限
- 当前入口为 `python -m bench.multihop_rag.full_eval`，开关见 [multihop_rag/README.md](multihop_rag/README.md)

### [LoCoMo 对话记忆](locomo/README.md)

长期对话记忆评测（10 对话 / 272 会话 / 1922 QA，5 类能力）。**框架 ingest 建图、agent
查询**：每会话一次 `mcs.ingest(work_id=对话)` 启用双轨事件（当下事件落 `__reality__`、
谈话中的事件落对话 universe 叙事时间轴），temporal 题经 `timeline(universe=对话)` 回答。

关键特性：
- **数据三源合成**（V2 base 主体 + caption 变体按 dia_id 移植 + V1 evidence 按换名映射移植）
- **双轨评测**：QA 轨 LLM-judge 主指标（口径对齐 Mem0/Zep）+ 检索轨 session 级 Recall@k（诊断副指标）
- **口径分离**：F1 / 时间容忍 / 检索 Recall 单列副表，不混入主 judge 对比表
- 每对话独立 db；先 conv-26 试点（~5M token）再放量（全量 ~49M；检索轨复用 QA 轨触达节点、零额外 LLM）

## 输出管理

- `outputs/` 目录已加入 `.gitignore`，输出文件不提交
- 评测报告存放在 `reports/` 目录，提交到版本控制

## 启动脚本规范

每个脚本：
- 尽量无需命令行参数（`agent_build.py --limit`、`agent_eval.py` 等冒烟/放量脚本除外），配置硬编码或从配置文件读取
- 文件名清晰表达用途
- 输出目录、db 路径等固定在脚本中
