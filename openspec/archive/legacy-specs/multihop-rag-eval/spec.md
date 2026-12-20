## Purpose
定义 MultiHop-RAG 评测流程，包括数据加载与子集过滤、共享图构建（build-once）、查询评测及 Hit/MRR 指标计算。
## Requirements
### Requirement: MultiHop-RAG 数据加载

The system SHALL provide a loader that reads MultiHop-RAG `corpus.json` (documents) and `MultiHopRAG.json` (queries with evidence), and supports corpus subsetting with synchronized query filtering.

#### Scenario: 加载语料与查询

- **WHEN** 调用加载器并提供 `corpus_path` 与 `queries_path`
- **THEN** 框架 MUST 返回文档列表（含 title、body、source、published_at、url）与查询列表（含 query、answer、question_type、evidence_list）

#### Scenario: 数据缺失时的明确报错

- **WHEN** `corpus_path` 或 `queries_path` 不存在
- **THEN** 框架 MUST 抛出清晰错误，提示从 HuggingFace `yixuantt/MultiHop-RAG` 下载数据集

#### Scenario: corpus 子集与 query 过滤

- **WHEN** 指定 `corpus_subset=N`
- **THEN** 框架 MUST 采样 N 篇文档，并 MUST 只保留 `evidence_list` 来源文档全部落在已采样子集内的 query（证据不可达的 query 被排除）

#### Scenario: 全量不过滤

- **WHEN** `corpus_subset=None`
- **THEN** 框架 MUST 摄入全部文档并保留全部 query

---

### Requirement: 共享图构建（build-once）

The system SHALL build a single shared, persisted MCS graph by ingesting the entire (possibly subset) corpus, and SHALL skip already-ingested documents on resume.

#### Scenario: 全语料摄入同一实例

- **WHEN** 执行构建
- **THEN** 框架 MUST 创建**一个**共享 MCS 实例（`sqlite_storage.path` 指向持久化 db，而非 `:memory:`），并 MUST 把每篇文档逐块 `ingest()` 进该实例；MUST 传入 `doc_id`（文档标识）、`chunk_id`、`section_title` 元数据以填充 source_tracking

#### Scenario: 重复构建自动跳过

- **WHEN** 在已存在的 db 上再次构建
- **THEN** 框架 MUST 依赖 `idempotency_check` 跳过已摄入的文档块，不重复消耗 LLM

#### Scenario: 复用已建图查询

- **WHEN** 构建完成后进入查询阶段（或重启后 resume）
- **THEN** 框架 MUST 通过 load-on-startup 复用已落盘的图，不重新摄入

---

### Requirement: 查询→证据映射与检索指标

The system SHALL convert each query's **agent 触达节点**（经记忆 agent `search` / `associate` / `reason` 等工具游走图底座触达的节点，由评测侧遍历 `CapturingMemory.records`（每条含 `nodes`）按出现序去重聚合——含 search 种子 + associate 一跳邻居）into a ranked list of source documents and compute retrieval metrics against the gold evidence documents。

> 框架读查询管线（`mcs.query()`）已随 retire-framework-query-pipeline 退役删除；检索映射改由 agent 触达
> 节点驱动。`CapturingMemory`（评测子类）MUST 捕获 agent 探索期实际触达的全部节点（search 种子 +
> associate 邻居，与 `MemoryStore._do_associate` 同口径：`get_relations` 一跳、互斥前置、`limit` 截断、
> universe 封闭由存储原语保证）；MUST NOT 因 `super()._do_associate` 仅返回渲染文本而丢弃邻居身份（否则
> 多跳 `reached_gold` / `hit@k` 系统性低估）。

#### Scenario: agent 触达节点映射到来源文档

- **WHEN** 记忆 agent 对某 query 完成多步探索（search + associate + ...），调用方从 `CapturingMemory.records` 的各 `nodes` 字段聚合、按节点触达顺序去重得到触达节点 `List[Node]`
- **THEN** 框架 MUST 从每个 node 的 `extensions["source_tracking"]["sources"]` 取来源文档标识（一个概念有多个来源时取并集），按节点触达顺序去重得到"来源文档有序列表"
- **AND** 触达节点 MUST 含 associate 一跳邻居（不只 search 种子）——否则多跳可达性被低估

#### Scenario: associate 邻居纳入触达集

- **WHEN** agent 经 `associate(seed_id, limit)` 拉取一跳邻居
- **THEN** `CapturingMemory._do_associate` MUST 把邻居节点身份记入 `records['nodes']`（与基类 `_do_associate` 同口径）
- **AND** 渲染给 agent 的工具结果文本 MUST 逐字等同基类 `MemoryStore._do_associate` 输出（agent 行为不漂移）

#### Scenario: 计算 Hit@k / MAP@k / MRR@k

- **WHEN** 已得到触达文档排名与该 query 的 gold 证据文档集合
- **THEN** 框架 MUST 在配置的每个 k 上计算 Hit@k（top-k 命中的 gold 文档召回率）、MAP@k、MRR@k

#### Scenario: 查询返回空

- **WHEN** agent 触达节点为空
- **THEN** 框架 MUST 记该 query 检索结果为空（所有 k 上 Hit/MAP/MRR 计 0），不报错

### Requirement: null_query 诊断

The system SHALL evaluate `null_query` items separately from retrieval recall.

#### Scenario: null_query 不计入召回

- **WHEN** query 的 `question_type == "null_query"`
- **THEN** 框架 MUST 将其从 Hit@k/MAP@k/MRR@k 统计中排除，并 MUST 单独报告检索克制度诊断（如平均返回文档数）

---

### Requirement: 评测运行器与断点续跑

The system SHALL provide the benchmark as split scripts: build (`scripts/build.py` / `_common.build_graph`, only builds the graph), agent query + metrics + report (`scripts/agent_full_run.py`, reads an externally-built `graph.db`), and case analysis (`scripts/agent_case_study.py`); there is no single entry-point runner that drives build + query + metrics in sequence.

#### Scenario: 完整评测流程

- **WHEN** 运行评测
- **THEN** 框架 MUST 经 `scripts/build.py` 加载数据（+子集过滤）并构建共享图，再由 `scripts/agent_full_run.py` 读已建 `graph.db` 逐 query 检索并映射证据 → 计算并输出 Hit@k/MAP@k/MRR@k 及 null_query 诊断（构建与查询分离为不同脚本，非单一 runner 依次驱动）

#### Scenario: 两层断点续跑

- **WHEN** 评测中断后以 resume 重启
- **THEN** 框架 MUST 复用已落盘的图（ingest 阶段靠 idempotency 跳过），并 MUST 依据 query 进度文件跳过已评估的 `query_id`

#### Scenario: 增量落盘

- **WHEN** 每个 query 评估完成
- **THEN** 框架 MUST 增量落盘检索结果与进度，崩溃不丢已完成工作；stdout 输出 MUST 为 UTF-8 安全

---

### Requirement: 评测配置

The system SHALL provide a JSON config (`bench/multihop_rag/config/default.json`) plus per-script CLI/script params; there is no config dataclass (config is consumed as JSON + argparse args).

#### Scenario: 配置项

- **WHEN** 检查配置字段
- **THEN** MUST 包含 `corpus_path`, `queries_path`, `corpus_subset`, `llm_backend`, `token_budget`, `k_values`, `resume`（JSON + 各脚本形参）；可选 `whole_doc` / `max_chunks_per_doc` / `exclude_null` / `rerank*` / `doc_rerank*`；`db_path` / `output_dir` 经各脚本 `--output` / `--db` 传入（不在 JSON 内）

#### Scenario: 默认值

- **WHEN** 不提供配置（用参考 `config/default.json`）
- **THEN** 默认为 `corpus_subset=200`（参考样例，非库强制）、`llm_backend="deepseek"`、`k_values=[2, 4, 10]`、`resume=true`（默认值分散在各脚本与参考 JSON，无统一 dataclass 承载）

