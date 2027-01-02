# LoCoMo 对话记忆评测

[MCS v0.3.0 全量冻结评测（1,986 题）](reports/full-official-v030-state-1540-20261228.md) · [逐题评分](reports/v030-scores-20261228.csv)

## 原始 LoCoMo-10 的盲评

`native_eval`、`eval_existing_graph` 和 `full_context_eval` 读取
[`locomo10.json`](https://github.com/snap-research/locomo/blob/main/data/locomo10.json)。
10 段对话共有 1,986 题，其中第 1–4 类共 1,540 题，第 5 类有 446 道对抗题。
下文的 1,922 题属于另一份 V2 数据。

### 生成答案

三个入口默认保留原始回答。仅在需要单独研究表达格式时使用
`--answer-format postprocess`，它会多调用一次模型。示例使用现有图库，目录名与会话 ID 对应。
只有建图采用时间戳发言行时才加 `--turn-lines`。额度按实际用量设置，示例中的上限按单个会话计算。

```powershell
python -m bench.locomo.eval_existing_graph outputs/state/conv-30 --sample conv-30 --source-db graphs/conv-30/graph.db --turn-lines --metacognition-mode state --exclude-adversarial --count 1540 --cap 15000000
```

`--count` 是单个会话的上限。抽样会按类别轮流取题。全量实验应对每个会话使用同一代码、模型和配置，
分别写到 `outputs/state/<sample_id>`。复现实验使用新目录，断点续跑使用原命令加 `--resume`。
不要直接复用旧版本的 off 组作为新版本的消融对照。

### 评分与复核

先离线验证。以下命令假设已设置裁判的模型名和服务地址。实际评分时移除 `--validate-only`，
并为评分进程设置对应服务的 `MCS_API_KEY`。不要把密钥写入命令行或报告。

```powershell
python -m bench.locomo.judge_eval outputs/judge --all-conversations --run state=outputs/state --model $env:JUDGE_MODEL --base-url $env:JUDGE_URL --cap 5000000 --validate-only
```

- `--all-conversations` 逐会话检查数据集中的全部非对抗题，按题目汇总。原始题号跨会话会重复，报告使用
  `sample_id/题号`。可重复传入 `--run 标签=根目录`。全量模式拒绝异版本对照和同名裁判模型，
  服务端模型别名和底层家族仍需实验者核实。
- 单会话用 `--sample conv-30 --run state=outputs/state/conv-30`，默认按该目录的 `config.json`
  检查题号。用 `--all-non-adversarial` 要求该会话的全部非对抗题，`--require-independent`
  要求不同模型名。仅历史诊断可用 `--allow-mixed-code`，报告记录版本差异。
- 默认协议 `mcs-strict` 为项目自定义语义评分。只有完整正确计 1 分。盲评和
  [原始 F1 规则](https://github.com/snap-research/locomo/blob/main/task_eval/evaluation.py)
  使用相同的 `--field raw_reply`。选择 `--field reply` 可评估插件后的答案。以前报告中的
  F1 可能来自插件短答，不能直接和新报告中的原始答案 F1 比较。
- 复用外部二分类裁判时用 `--judge-template path/to/template.json`。JSON 中可选 `system`，
  必填 `user`，后者必须包含 `{question}`、`{gold_answer}`、`{candidate_answer}`。
  每题一次独立判定，返回 `{"label":"CORRECT"}` 或 `{"label":"WRONG"}`，只支持非对抗题。
  报告会记录模板摘要。比较其他项目时同时核对裁判、模板、投票次数、答题模型和题目范围。
- 评分中断后重新执行相同命令即可。成功项从 `verdicts/` 读取，失败项重新判分。
  `--cap` 是输出目录累计额度，续跑可提高。核对 `progress.json` 已完成后再使用
  `report.json`。更换数据、模型、答案、评分代码或模板须使用新目录。

## V2 数据与旧版双轨评测

> LoCoMo（ACL 2024, arXiv:2402.17753）面向**长期对话记忆**的评测基准。10 个虚构人物对
> 的多轮对话（272 会话 / 5882 轮 / ~182K token）+ 1922 道 QA，覆盖 5 类能力。设计依据见
> `openspec/changes/conversational-memory-bench/`（proposal / design / specs）。

## 为什么是 LoCoMo

MCS 的**双轨事件模型**（当下事件 vs 谈话中的事件）、universe 时间轴、互斥关系、agent 工具
（timeline/search）恰恰是为长期对话记忆设计的——LoCoMo 几乎为 MCS 的能力面定制：

| 能力 | LoCoMo 题型（V2 数量） | MCS 对应 |
|---|---|---|
| 时间推理 | temporal（cat 2，308） | ③b 叙事事件层 + universe 时间轴 + `timeline` 工具 |
| 错误归因检测 | adversarial（cat 5，438） | null 诚实口径 + 互斥边 |
| 跨会话推理 | multi-hop（cat 1，261） | BFS 语义游走 + agent 探索 |
| 单点事实 | single-hop（cat 4，821） | 基础检索 |
| 开放推理 | open-domain（cat 3，94） | 概念网络覆盖度 |

横向基线：Mem0 92.5%（LLM-judge，排除 adversarial）、Zep 94.7%（LLM-judge）、Human 87.9（token-F1）。

## 数据三源合成（D1）

- **V2 base conversation + QA 为唯一主体**（V2 是去污染换名版，迫使 agent 依赖真实检索
  而非模型权重背答案）。
- **caption**：按 `dia_id` 从 V2 caption 变体（默认 moondream，834 轮）移植 VLM caption。
- **evidence**：按换名映射（仅由两版 `speaker_a/b` 机械建立，词边界 + 大小写不敏感，**不经
  LLM**）把 V1 evidence 移植到 V2 题（命中率 ~97%，诊断用）。

数据拉取见 [`data/README.md`](data/README.md)。`LoCoMoDataLoader` 校验类别分布
`{1:261, 2:308, 3:94, 4:821, 5:438}`、caption 移植数 834、evidence 命中率 ≥ 95%（漂移报错）。

## 双轨事件（D3/D4）

每会话一次 `mcs.ingest(IngestInput(content, timestamp=会话ISO, work_id=sample_id))`：

- **当下事件**（摄入行为，规则产生）：落 `__reality__` 时间轴（"这场对话 5 月 8 日发生了"）。
- **谈话中的事件**（③b `extract_work_events` LLM 抽取）：落对话 universe 叙事时间轴
  （"Sarah 5 月 7 日去了互助会"）——temporal 题的答案来源（经 `timeline(universe=对话)` 查询）。

> 相对时间（"yesterday"）→ 绝对日期的解析依赖配套 change `work-event-anchor-resolution`
> （T0，独立框架 change）。未落地前 temporal 类如实反映缺口（~71% 题受影响）——这本身是
> 有价值的基线。

每对话独立 SQLite db（`locomo_{sample_id}.db`，D4）。

## 双轨评测（D5/D7）

- **QA 轨**（1922 题，主指标）：`agent.chat(question)` → LLM 生成答案 → LLM judge 判对错。
  agent 工具集含 `timeline`（temporal 题查叙事时间轴）。adversarial 弃答判定交 judge（不用
  关键词匹配）。
- **检索轨**（evidence 题，诊断副指标）：`LoCoMoCapturingMemory` 捕获记忆 agent 触达节点
  （search 种子 + associate 邻居 + timeline 事件 + read_source 回溯）→ 按 `chunk_id` 的
  **触达序**映射为 session 级 Recall@k（any/all-evidence hit），落 `retrieval_results_*.jsonl`。
  **随 QA 轨同一次 chat 采集、零额外 LLM**（触达节点事后无法回算，故恒采无开关）。
  不经 `doc_rerank`：它按 `doc_id` 聚合，而 LoCoMo `doc_id` 恒为 `sample_id`、session 靠
  `chunk_id` 区分，过它会丢 chunk 信息。框架 `mcs.query()` 检索轨已随
  retire-framework-query-pipeline 退役。

**口径分离**（spec 硬要求）：主表仅 LLM-judge 正确率；F1 / 时间容忍 / 检索 Recall 为副表，
不混入同一对比表。

## 用法

```bash
# 0. 数据（探测复用 bench/longmemeval/data 下既有 clone，copy 到 bench/locomo/data）
python -m bench.locomo download

# 1. 试点：单对话 conv-26（194 题，~5M token 验证全链路）
python -m bench.locomo eval --sample-id conv-26

# 1b. 冒烟：限量每对话前 N 题（控成本验证链路）
python -m bench.locomo eval --sample-id conv-26 --max-questions 5

# 2. 汇总报告
python -m bench.locomo analyze

# 或全流程（限量 N 对话，conv-26 优先）
python -m bench.locomo all --max-conversations 1
```

环境变量（`.env`）：`DEEPSEEK_API_KEY`（必需）、`DEEPSEEK_MODEL`（默认 `deepseek-chat`）、
`DEEPSEEK_BASE_URL`。

断点续跑：建图按 db 文件存在跳过；评测按 qid 跳过（`results.jsonl` append 模式）。

## 成本（基于 golden_cage 实测重估）

| 阶段 | 预估 token | 说明 |
|---|---|---|
| Ingest（272 会话） | ~2M | 每次 ~7K（extract_concepts + judge_relations + extract_work_events + 守门） |
| Agent QA（1922 题） | ~42M | 每题 ~22K（agent 多轮工具循环） |
| LLM judge（1922 题） | ~5M | 每题 ~2.5K |
| 检索轨 | 0 | 复用 QA 轨同一次 chat 的触达节点，纯图读、零额外 LLM |
| **合计** | **~49M** | |

**策略**：先跑 conv-26 单对话（~5M）验证全链路（③b 抽取质量、narr_timestamp 可排序比例、
timeline 命中率），确认后再放量。

## 结构

```
bench/locomo/
├── data.py              # 三源合成装载（LoCoMoDataLoader）
├── builder.py           # 对话式 ingest 建图（双轨事件）+ selfcheck_graph
├── metrics.py           # judge 主指标 + F1/时间容忍副指标 + 检索 Recall@k
├── __main__.py          # CLI：download / build / eval / analyze / all
├── scripts/
│   ├── download_data.py # 数据拉取（探测复用 copy）
│   ├── agent_eval.py    # QA 轨 + 检索轨 + 编排
│   └── analyze.py       # 汇总 REPORT.md（口径分离 + 基线对比）
├── config/default.json
├── data/                # 数据（不入 git）
└── outputs/             # 图 db + 结果 jsonl + REPORT.md（不入 git）
```

## 当前原生 Graph 官方原始数据评测（2026-12）

新增入口 `native_eval.py` 直接使用产品的 `Graph.ingest_documents` 与默认 `MemoryAgent`，直接复用产品检索策略。默认评测直接评估 Agent 的原始回答；设置 `--answer-format postprocess` 后才在 Agent 完成回答后使用独立短答案格式插件，避免解释与引用影响官方 F1。输入为官方 `locomo10.json`，1986 题、10 个独立对话库。使用原文的说话者、会话时间和已有 BLIP 图片描述；不会读取标准答案、证据编号、摘要或事件标注用于建图与检索。每次运行选择一个对话，按类别固定随机抽题（省略 `--count` 即该对话全量）。

先确保本机向量服务可用，安装评测额外依赖：

```powershell
python -m pip install nltk
python -m bench.locomo.native_eval bench/locomo/outputs/native-official-pilot --sample conv-26 --count 20 --workers 8 --build-workers 8 --cap 12000000
```

模型密钥从环境变量 MCS_API_KEY 或隐藏交互输入获取。默认模型为 DeepSeek-V4.1-Flash-1017，关闭推理，窗口 50K，使用本地 BGE-M3；模型计量和预算沿用 MultiHop-RAG 评测器。续跑同一目录加 `--resume`，原始数据、代码和选题等配置必须一致。一个目录只运行一个评测进程。

输出保存在 Git 忽略的目录。每块抽取缓存、图库、每道题的结果、用量账本和进度均可复用。建图完成后逐篇检查分块拼接是否与原文一致。报告使用官方源码中的归一化、Porter stemming、多答案及 adversarial 判分规则（对原始回答直接评分）。该规则的拒答短语匹配十分有限，不等同于语义正确率。证据诊断另列，通过真实回读范围与原始对话 utterance 坐标相交得到，完整读回的轮次也单独保存。第一轮不启用模型判分，后续可单独对保存的答案进行语义评判。

历史 V2 对话变体和旧运行结果独立保留，不与本入口直接混算。第一次试点先验证链路、用量和时间推理，再以其他对话作未调优对照，最后冻结产品策略并全量评估。


### 最终答案格式插件

可选开关 `--answer-format postprocess`（默认 `default`，直接评估原回答）。启用后在 Agent 完成检索和自然语言回答后，[LoCoMoAnswerFormatter](answer_format.py) 独立调用同一模型整理答案格式。插件只接收问题与原回答，不能调用图工具。原回答、格式整理后的回答、原证据追踪和格式整理 token 分别保存。产品的 Graph、Agent 和检索提示词均无需修改。

```powershell
python -m bench.locomo.native_eval bench/locomo/outputs/native-official-pilot-plugin --sample conv-26 --count 20 --workers 8 --cap 1000000 --answer-format postprocess --format-source bench/locomo/outputs/native-official-pilot
```

此命令从已完成的原回答开展格式整理对照，不重复查询。报告的单题累计 token 包含原查询加格式整理，当前运行使用量只统计格式整理调用。`--source-run` 则验证原有建库的语料、对话、模型、分块及产品代码指纹，复制图库后重跑查询。输出目录通过操作系统锁防止两个进程同时续跑。

之前曾试验将短答案要求放入整轮 Agent 系统提示，发现检索行为发生变化，故该实验入口已退役。结果仍保存在各自的运行目录中，并在试点报告中单列。

### 说话者身份预处理对照

`--speaker-identity` 仅使用原始 conversation 中的 `speaker_a`、`speaker_b`、每轮 `speaker` 及对话编号。每个分块附相同的对话参与者清单（P1/P2 仅在当前对话有效），每轮发言标注稳定说话者编号。发言内提到的同名第三人保持原文，不自动绑定。时间、发言原文及已有图片描述保持不变；按完整发言划分块，通过现有 manifest 接口传给原生批量建图。不会读 QA 及证据标签来处理语料，Graph 和 Agent 的模型提示词与写入管线保持原版。

```powershell
python -m bench.locomo.native_eval bench/locomo/outputs/native-official-pilot-speaker --sample conv-26 --count 20 --workers 8 --build-workers 8 --cap 12000000 --speaker-identity
```

conv-26 原格式 67 块，保留身份信息及整轮边界后为 81 块（同为 1400 字符上限）。本次对照会同时受到身份元数据和分块边界变化的影响。比较同名实体的实际来源、数量、答案分数、证据回读和 Token 消耗，再决定是否值得继续优化。保持对照测试的原始图与结果完整，禁止跨两种预处理配置复用图库。

### 显式参与者身份消歧提示对照

`--strict-participant-resolution` 在测评模型的请求边界，仅为实体消歧追加规则：同一对话的已知参与者身份由原始 speaker 字段声明，姓名或编号指向同一参与者且没有明确同名第三人的证据时，必须复用已有候选。普通实体和事实消歧原样执行。独立 Agent、建图抽取提示、Graph 代码与答案格式插件不变。

`--extraction-cache` 校验语料、模型、产品代码、分块及预处理配置，然后按分块正文哈希复制并验证每份抽取缓存。新建图不复用原图库、ID 或历史合并决策。

```powershell
python -m bench.locomo.native_eval bench/locomo/outputs/native-official-pilot-strict-resolution --sample conv-26 --count 20 --workers 8 --build-workers 8 --cap 6000000 --speaker-identity --strict-participant-resolution --extraction-cache bench/locomo/outputs/native-official-pilot-speaker
```

这是使用原始会话结构的评测专用身份约束实验，仍不能保证适合任意语料；在考虑产品默认策略之前需要独立同名第三人场景测试。结果与原格式、身份预处理两组单列。

### 别名语义与抽取语言独立对照

`extraction_probe.py` 使用同一份身份预处理后的语料分块，复用产品抽取、校验和计量管线，仅在评测模型请求中追加抽取提示。分别运行别名约束、语言约束及两者叠加，和已有抽取缓存比较。该步骤无需向量服务，也不执行消歧、图写入或查询。

```powershell
python -m bench.locomo.extraction_probe bench/locomo/outputs/native-extraction-alias-language --baseline bench/locomo/outputs/native-official-pilot-speaker --known-alias Melanie=Mel,Mell --workers 12 --cap-per-profile 2000000
```

`--known-alias` 仅供离线检查参与者别名归属，模型请求不包含其内容。每组独立计量并保存缓存；同一目录可加 `--resume` 继续。详见[实验报告](reports/extraction-alias-language-20261222.md)。

后续增加了 `--profiles entity-ownership`、`alias-evidence`、`alias-links`、`alias-definition` 四组对照。每组使用独立输出目录。`alias-definition` 仅在 JSON 示例旁定义别名语义，最终采用为产品默认抽取提示。评测器保留改动前的基础提示，以便继续进行同口径对照。详见[别名定义实验报告](reports/extraction-alias-definition-20261222.md)。
