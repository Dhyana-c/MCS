# MultiHop-RAG 检索评测

## 完整语料建图和随机抽题

[609 篇全库与 200 题首轮、异常重试结果](reports/graph_multihop_609.md)

先设置 `MCS_MODEL`、`MCS_API_KEY`、`MCS_BASE_URL`，并确认本地向量服务可用。以下命令会把公开语料发给模型，预计需要数千万 token。

```powershell
.venv\Scripts\python.exe -m bench.multihop_rag.full_eval bench/multihop_rag/outputs/full609-seed42 --seed 42 --count 200 --workers 12 --resolve-workers 8 --query-workers 6 --cap 60000000
```

按原始问题列表无放回抽样，固定题目 ID 和语料摘要。所有文章都进入同一张新图。并发预抽取并逐块校验。默认按语料顺序消歧入库。提高 `--resolve-workers` 后，不同文章交错提交，每篇内部的分块顺序不变。每批在同一张图上预判消歧，串行写入前重新检索，输入和候选证据完全相同时才复用判断。并行建库先计算消歧所需的实体、事实单点向量，完成后按长度分批补齐事件、原文和完整一跳索引。此期间 vector_jobs 有积压属于正常情况。提高 `--query-workers` 后各题使用独立上下文并共享只读图。重复抽取后仍不符合证据约束的条目和失去端点引用的条目单独存入 `quarantine/`，不写入图。连续四次拿不到合法结构时，原文仍入库并建立原文索引，报告用 `unparsed_chunk` 计数，不为该块生成未经校验的知识。完整回读每篇文章并确认向量队列已清空后再开始答题。评测使用同一张图，不开启写时压缩和查询永久纠错。无答案题参与整段精确匹配，证据指标记为空并从对应均值剔除。

输出目录中的 `config.json` 固定样本，`report.json` 记录当前进度、结构和汇总，`answers/` 保存逐题结果。中断后使用同样的命令追加 `--resume`，避免多个进程同时写同一目录。已校验抽取结果、已入库分块和已保存的答题结果会复用。

`usage.json` 按抽取、消歧、查询累计供应商返回的输入与输出，推理计数包含在输出内。每次请求先按窗口上限预留 token，默认 50,000，再按服务端用量结算。未能确认用量的请求保留预留数。因此 `charged` 是本地保护计数，不能用它推断账户余额。切勿把密钥写入脚本或报告。

### 固定图库复测和离线回放

仅第一条命令调用模型。新目录从完成的建库目录复制 SQLite 快照，用新预算运行相同题目。校验样本、模型、语料、分块、已回读篇数和向量队列。可加 `--stop-after 12` 暂停，再移除该参数，加 `--resume` 继续。基线对照时去掉 `--evidence-guidance` 并使用另一输出目录。请在仓库根目录执行。

```powershell
$root = "bench/multihop_rag/outputs"
$base = "$root/full609-seed42-repair"
$run = "$root/focus609-reproduction"
.venv\Scripts\python.exe -m bench.multihop_rag.full_eval $run --query-from $base --window 120000 --query-workers 8 --cap 18800000 --evidence-guidance
.venv\Scripts\python.exe -m bench.multihop_rag.graph_quality $run
.venv\Scripts\python.exe -m bench.multihop_rag.replay_sources $run "$base/retry" --split 60
```

`graph_quality.json` 只用数据库和标准证据检查结构及引文覆盖。独立的 `replay.json` 按抽题顺序划分开发和验证子集，用同一产品排序函数回放新旧候选。历史记录缺少结构化观测时，只使用已保存的文档候选和来源区间。文档 ID 跨空间有歧义时拒绝旧记录回放。查询过程中不读标准证据，离线比较不会重写答案。[本次结果](reports/focus609.md)

### 补关系与文档检索评测

以下命令从已完整回读的基线做 SQLite 备份，保留抽题 ID 和基线用量。仅在新目录补关系并运行检索。默认由程序直接比对标准文档，不调用模型判分。中断后追加 `--resume`。

```powershell
.venv\Scripts\python.exe -m bench.multihop_rag.full_eval bench/multihop_rag/outputs/full609-seed42-repair --repair-from bench/multihop_rag/outputs/full609-seed42 --workers 16 --resolve-workers 8 --query-workers 8
```

建图和修复分别调用产品的 `Graph.ingest_documents` 和 `Graph.repair_pending`。修复期间关闭向量召回，复用原文已知 ID、别名和参与者一致的事实候选，由配置的模型消歧。答题前补齐本地向量索引。答题只收到问题和工具结果。

如需额外评估答案语义，显式传入 `--grade`。只有开启此选项才会向判分模型发送标准答案、标准证据和模型答案。正常终止且得到肯定判决才计对，判分格式失败单列。使用同一个模型自评有偏差。

默认查看 `report.json` 中的 `retrieval_summary`，使用 `ranked_used` 的文档排名。对 K = 2、4、10 分别计算 Hit、Recall、MAP、MRR 和全部标准文章找齐率 `all_hit@K`。例如 `all_hit@10` 统计前十篇覆盖全部标准文档的题目占比。无答案题不计入分母。

报告中的 `ranked_docs` 是触达节点按来源聚合后词法排序，`ranked_used` 优先放模型声明使用的来源，`evidence_retrieval` 只计能在原文校验的引用。三者复用旧版 `aggregate_metrics`，无答案题单列。历史报告仅抽有答案题，样本、模型及建图方式也不同。不要把 Hit@10 当作答案准确率。

### 仅重试异常终止

完整运行结束后，使用原命令追加 `--resume --retry-failed --window 120000`。按实际模型限制设置窗口，日常工作预算保持 50,000，只有完整节点放不下时才可使用预留空间。仍受原任务总量上限约束。收尾时遇到模型把工具调用写成正文，Agent 沿用原有的纯文本重试，最多一次，重试也经过预算校验。

程序仅按首轮终止类型筛选，正常结束的答题直接复用，仅指定 `--grade` 时复用已有判分或补判，不根据对错重试。首轮报告和逐题文件不变，合并结果另存 `retry/`，原目录 `usage.json` 累加两轮用量。复跑同一命令可继续未完成的重试。对比时同时报告首轮与重试后结果。

## 实体、事实和事件建图评测

在项目根目录设置环境变量 `MCS_API_KEY`、`MCS_BASE_URL` 和 `MCS_MODEL`，启动本机 BGE-M3 服务（端口 11345）。下面的命令会把所选公开文章发送给配置的模型，使用全新的输出目录。

```powershell
.venv\Scripts\python.exe -m bench.multihop_rag.graph_eval bench/multihop_rag/outputs/trial --ids bc79ef6d08f6 --distractors 0 --maintain
```

- 使用金标来源选取完整文章，按语料顺序写入同一个 Graph。每篇包含标题、来源、发布时间、正文。建图不传问题、答案或证据句。默认额外加入 1 篇最短的干扰文章。可给 `--ids` 传多个题号，例如再加比较题 `83531196fdaa` 和时间题 `0a13fbdcf1ad`。不支持无答案题和单来源题。
- 默认每块最多 1400 字符，每次请求使用 50,000 窗口和 8,192 输出预留，启用 UTF-8 字节估算，关闭推理。任务累计预算 `--total` 默认 262144。报告保留逐调用用量。每万字符开销只统计建图调用，输出已包含推理部分。
- `graph.db` 和 `report.json` 存在输出目录。建图异常时保留已提交分块，用相同参数追加 `--resume` 重跑，沿用先前预算消耗。可提高总预算。写入完整性校验通过后才开始问答。查询终止原因请看 `termination`，失败和预算中止计入分母。
- `--maintain` 在首轮查询后执行一次维护，最多检查四个达到压力阈值的节点。发生实际剪边时重测同一批问题。检查每条缺失方向的替代路径和剩余压力。事件不参与压缩。未触发维护时没有压缩效果数据。

| 报告字段 | 解释 |
| --- | --- |
| `gold_span_coverage` | 逐条标准证据句计算事实和事件引文覆盖的字符比例，再平均。只反映文本重合，不能证明语义正确 |
| `chunk_recall_at_5` | 用题目直接混合检索原文，前五块内完整出现的标准证据句占比，独立于问答循环 |
| `cited_recall` / `cited_sentence_recall` | 最终引用的可核对原文覆盖的来源比例 / 完整证据句比例。只引用预览或实体不计分 |
| `best_cited_overlap` | 每条标准证据句与同一来源中单个最佳引用片段的字符重合比例。跨块证据可能低估 |
| `exact` | 去掉引用、忽略大小写和标点后的整段答案精确匹配。带解释的正确答案也可能失分 |
| `max_view_bytes` | 完整一跳视图的最大 UTF-8 字节数。与图视图上限比较，不等于模型 token 数 |

### 本机小样本记录

题目 `bc79ef6d08f6`，DeepSeek-V4.1-Flash-1017，BGE-M3，2 篇完整来源，0 篇干扰，10 块。建图中途遇到 JSON 格式错误后续跑。最终逐字核对两篇文章成功，106 个实体、78 条事实、3 个事件、27 条缺端点的待处理记录。Spotify、AI、generative AI 都跨文档合并。414 条有向边，最大一跳 1991 字节，未触发压缩。建图 11 次抽取、10 次消歧，输入 12634、输出 11237、推理 0 token，向量服务处理 537 条输入。两条标准证据的引文字符覆盖率均值 97.51%。

首轮回答 Spotify，引用涉及两篇来源，完整证据句命中 0/2。当时还没有记录引用区间，无法回查片段重合比例。调整评测提问要求读取原文块后，在同一图的副本上复测。模型回答 Spotify 并附加解释，整段精确匹配失败，完整证据句命中 1/2。独立原文检索中两条证据分别排第 5 和第 1。单题试跑仅验证流程，无法估算全库准确率、同名误合并率或事件时间准确率。

## 原有插件检索评测

在 MCS 的 **Phase-1 能力区间**内对"跨文档多跳检索"做评测。
**一次建图、多 query**：把整个语料摄入**同一张共享持久图**，再对所有 query 做检索。

> 本节起至「子图大小约束」记录的是 0.1.x 插件时代的检索入口：`python -m bench.multihop_rag`、`mcs/plugins/postprocess/rerank.py`、`SQLiteStoragePlugin` 等已随 0.2.0 的插件管线退役，其中的命令无法运行。当前入口见上文 `full_eval.py` / `official_probe.py`，互补重排实现位于 `bench/plugins/doc_rerank.py`。

## 数据下载

数据集放在 `bench/multihop_rag/data/` 目录下（已包含在项目中）：

- `multihoprag_corpus.json`（609 篇新闻文档：title/body/source/published_at/url/author/category）
- `multihoprag_qa.json`（2556 个 query：query/answer/question_type/evidence_list）

如需重新下载，可从 HuggingFace `yixuantt/MultiHop-RAG` 获取：`huggingface-cli download yixuantt/MultiHop-RAG --repo-type dataset`

## 用法

```bash
# 先估算首建图成本（不调用 LLM）
python -m bench.multihop_rag --dry-run --corpus-subset 50

# 小规模真实评测（采样 50 篇文档，自动过滤到证据可达的 query）
python -m bench.multihop_rag --corpus-subset 50 --k 2,4,10

# 全量（一次建图很贵，之后 query 复用该图）
python -m bench.multihop_rag
```

关键参数：`--corpus-subset N`（采样 N 篇文档并同步过滤 query）、`--db`（共享图落盘路径，
复用即续跑）、`--k`（逗号分隔）、`--max-chunks`（每文档最多切块数，控成本）、`--no-resume`、
`--dry-run`、`--exclude-null`（只评非 null 的可达 query）。API key 从环境变量
`DEEPSEEK_API_KEY` 读取（CLI 会尝试自动加载项目根 `.env`）。

## agent 方式建图（与固定流程对照）

`scripts/agent_build.py`：ReAct agent（learn/search）逐篇新闻决策写入，
通用循环在 `bench/agent_build.py`（与 `bench/golden_cage` 共享）。语料保真（learn 钉死
`title: body` 全文，同框架 `whole_doc` 口径）+ doc 级溯源（`doc_id=title`）+ 按
`document_chunks` 断点续跑；agent 未调 learn 强制补写（`forced` 计数）。

```bash
.venv/Scripts/python.exe bench/multihop_rag/scripts/agent_build.py --limit 3  # 冒烟
.venv/Scripts/python.exe bench/multihop_rag/scripts/agent_build.py           # 全量 609（续跑）
```

产出 `outputs/agent_build/`：`graph.db` / `build_log.jsonl`（逐篇轨迹：tool_seq /
forced / token / 耗时）/ `build_llm_calls.jsonl`。实测约 60s/篇（deepseek-chat，
T=16000），全量约 10 小时。建成的图可直接被 `agent_full_run.py` / `--db` 类查询复用。

## 查询重排（reranker）与零成本验证

`query()` 召回好但**排名差**（gold 文档中位 rank 36/~165），是 Hit@k 偏低的主因。
零成本词法重排可把 recall@10 从 0.14 拉到 0.81。重排做成一个 **opt-in** 的
`query_postprocess` 插件（`mcs/plugins/postprocess/rerank.py`），用查询给 `query()` 返回的
节点打相关性分 → 过滤 → 降序 → 截断 top-N。**默认不启用**，不影响既有评测基线。

bench 侧开关（仅作用于 query 阶段，**不重建图**）：

| 参数 | 含义 | 默认 |
|---|---|---|
| `--rerank` | 启用相关性重排（lexical 打分器，零额外 LLM 调用） | 关 |
| `--rerank-top-n N` | 重排后截断 top-N（`0`=不截断） | 10 |
| `--rerank-min-score F` | 过滤阈值，低于该分丢弃（默认不误杀） | 0.0 |

**验证流程（在现有图上、近乎零成本）**：

1. 先做**零 LLM** 的 reload 自检——序列化修复后，`SQLiteStoragePlugin.load()` 能把历史
   db 里的 `source_tracking` 还原成可用的 `Source`（含向后兼容历史字符串化格式），
   `retrieved_docs` 非空。不需要 API key、不调用 LLM。
2. 再做重排 A/B：复用同一张 `--db`，分别跑**不带**与**带** `--rerank` 的 query 阶段，对比
   `metrics.json` 的 Hit@k / MAP@k / MRR@k。query 阶段只走查询管线，成本远低于建图；
   idempotency 会跳过已摄入的块，**不会重建那张图**。

```bash
# 基线（不重排）
python -m bench.multihop_rag --db ./multihop_bench.db --output ./mh_baseline
# 重排（同一张图，仅 query 阶段不同）
python -m bench.multihop_rag --db ./multihop_bench.db --rerank --rerank-top-n 10 --output ./mh_rerank
```

打分器可插拔：`LexicalScorer`（已实装）之外预留了 `EmbeddingScorer` / `LLMScorer` 接口位，
用于后续接住"桥接文档不含查询词"的真·多跳（当前未实装）。

### 节点级 vs 文档级重排（`--doc-rerank`）

上面的 `--rerank` 是**节点级**重排（核心 `query_postprocess` 插件，排的是 `List[Node]`），
但本评测的指标是**文档级**。「节点级排序 → 节点→文档映射」这层会**稀释/错位**：文档名次由它
第一次出现的节点决定，未必是该文档最相关的代表。实测节点级把 recall@10 从 0.140 提到 0.226，
仍远低于离线 POC 的 0.81——差距主因就是这层粒度错配。

`--doc-rerank` 沿用文档级重排（`bench/plugins/doc_rerank.py`，bench 专用）：把召回节点按 `doc_id` 反向聚合成候选文档，对每篇文档用查询对「文档级文本」
（`doc_id` 标题 + 该文档下召回节点的 name/content/statements 聚合）直接打**词法**分、排序、截断。
排序对象 = 评测对象 = 文档，绕过映射稀释。与节点级 `--rerank` **正交**，默认 opt-in。

| 参数 | 含义 | 默认 |
|---|---|---|
| `--doc-rerank` | 启用文档级重排（bench-only，词法、零额外 LLM 调用） | 关 |
| `--doc-rerank-top-n N` | 文档级重排截断 top-N（`0`=不截断） | 0（不截断） |

三方对比（同一张图、同口径，仅 query 阶段不同）：

```bash
# baseline（节点 rank 序映射文档）
python -m bench.multihop_rag --db ./multihop_bench.db --exclude-null --output ./mh_baseline
# 节点级重排
python -m bench.multihop_rag --db ./multihop_bench.db --rerank --rerank-top-n 0 --exclude-null --output ./mh_node
# 文档级重排
python -m bench.multihop_rag --db ./multihop_bench.db --doc-rerank --exclude-null --output ./mh_doc
```

## 指标口径

- **文档级**召回：query() 返回的节点经 `source_tracking` 映射回来源文档（doc_id = 文档 title），
  与 gold `evidence_list` 的来源文档比对。比官方 chunk 级粗，是 MCS 的诚实粒度，仅作自我诊断/纵向对比。
- `null_query`（语料中无答案）从 Hit@k 中排除，单独报"平均检索文档数"作为抗干扰诊断。
- 按 `question_type`（inference/comparison/temporal）分组 + overall 汇总。

## 子图大小约束 + 中间概念抽象（subgraph-bounding · 实验）

诊断发现 MCS 的语义层在碎片化图上**空转**（约 1.1 次 LLM/query、召回几乎全靠词法种子，见上文重排报告）。`subgraph-bounding` 立一条统一原则：**任何节点的子图超过上下文容量，就用 LLM 提一个中间概念节点把成员归纳分层**——建图与查询共用同一套：

- **token 估计修正**：`TokenBudget.estimate` 从 `len//2`（英文高估约 2×）改为「CJK ~1、拉丁/数字 ~4 字符/token」，并预留真分词器注入口。它是所有 token-aware 判据的底座。
- **token-aware fanout 阈值**：`fanout_reducer` 触发由「邻域渲染 token > 窗口」判定（替掉硬编码 12），`floor` 兜底。
- **真正建中间概念节点**：`fanout_reducer` 经 `decide_hub` 归纳后**新建/提拔中间节点 + 星型重组边**（补完原来「只标记」的图手术）。
- **查询侧虚拟根种子图**：阶段② 召回的扁平种子挂一个临时虚拟根，复用同一套 fanout reduce 递归归纳成分层种子图、中间概念作种子。由 `MCSConfig.seed_graph_bounding` 驱动，**默认 `True`**（保证核心不变量）；置 `False` 回退既有基线。

**verify 思路**（测试阶段：重建小图、不做成本优化/offline）：

1. 重建一张小图——建图时 `fanout_reduce` 自动跑、长出中间概念层；
2. 跑 query 对比 开/关 `seed_graph_bounding`，看**语义遍历是否展开**（LLM/query↑、子图分层）、候选召回能否突破 86%、recall 增量；
3. 图诊断对照：最大连通分量占比↑、孤立率↓。

**成本**：提中间概念是 LLM 调用，建图/查询时 LLM/query 会上升——测试阶段先接受、聚焦验证机制能否让语义层动起来，成本优化（缓存/批次）留后期。

**与 `graph-construction-quality` 的关系**：本机制是其 §4（hub/社区）的聚焦落地，并扩展到查询时种子图 + token 估计修复；跨文档链接增强、有向/带类型边等留那个研究型大伞。
