# API 参考

[文档索引](INDEX.md) · [上手指南](getting-started.md) · [配置说明](configuration.md) · [迁移与兼容边界](migration.md)

本页列出提交 `47c2169` 之后的公开 Python API，签名与当前代码一致。

## 1. 顶层导出（`mcs`）

`mcs/__init__.py` 导出：`Graph`、`Embedding`、`RequestBudget`、`Store`、`Cut`、`MCS`、`MCSConfig`、`MCSBuilder`、`Phase1Builder`、`create_mcs`、`get_phase1_plugin_registry`（**不含 `create_agent`**；请从 `mcs_agent` 导入 `create_agent`）。

## 2. 原生核心 `Graph`（`mcs/core/graph.py`）

```python
Graph(
    path,
    *,
    llm=None,
    budget=None,
    embedding=None,
    view_bytes=12000,
    auto_split=False,
    auto_revise=False,
    trace_path=None,
    readonly=False,
    citation_memory=True,
)
```

- `path`：SQLite 文件路径或 `":memory:"`。若已有旧插件库，`storage_layout` 会拒绝以原生格式打开。
- `readonly`：默认 `False`。设为 `True` 时以 SQLite URI `mode=ro` + `PRAGMA query_only=ON` 物理只读打开已存在的原生库，跳过建表、`VECTOR_TRIGGERS` 与 `capacity.install`，拒绝不存在的文件和旧库且不修改原文件。
- `budget`：默认 `RequestBudget()`（`strict=True`，无 `counter` 时第一次 LLM 调用会报错）。
- `trace_path`：必须与 `path` 不同；默认关闭。
- **接口状态提示**：`Revisions.list_revisions / show / decide`（无模型人工审批）已通过单测与 BEAM `100K` 副本库修订核验；`mcs.core.step_ingest.IngestSessionManager`（四阶段可暂停增量建图）已通过离线自动化测试，随宿主驱动 MCP 模式处于 **Preview** 阶段（待真机交互验收），详见 [MCP Server](mcp-server.md) 与 [已知问题](known-issues.md)。

### 写入与建图

| 方法 | 签名 | 说明 |
|---|---|---|
| `ingest` | `ingest(text, *, defer_neighborhoods=False, **kwargs)` | 写入单块原文；可传 `doc` / `chunk` / `universe` / `data` / `structured_timestamp` / `structured_anchor` / `location`。重复块返回 `{"source": ..., "duplicate": True}` |
| `ingest_document` | `ingest_document(text, doc, universe=REALITY, chunk_chars=2400, *, version=None)` | 按字符上限与请求预算分块。已登记的版本沿用原布局，修改内容或需要重新分块时请升 `version` |
| `repartition` | `repartition(centers)` | 传入实体或事实 ID 列表，为旧库按当前窗口重算一跳分组，返回需要多组的中心及组数。无需模型 |
| `ingest_documents` | `ingest_documents(documents, *, checkpoint, chunk_chars=2400, workers=1, resolve_workers=1, progress=None, speakers=None, classify=None, adapter=None)` | 批量导入 `(doc_id, text)`，支持断点续跑、并发抽取/预判消歧、隔离校验失败项与批量建索引；`speakers` / `classify` 为可选的说话人绑定钩子（判定逻辑由调用方注入，核心不含提示词）。**注意**：当前 `bulk.py` 固定使用 `REALITY` 与 `version=None`。实体名、事件日期无法在原文逐字定位的抽取项会被校验拒绝（批量导入中隔离为失败项） |
| `commit_structured` | `commit_structured(content, timestamp=None, work_id=None, event_name=None, **kwargs) -> CommitResult` | 原子写入内容与显式结构化记录事件 |
| `ingest_structured` | `ingest_structured(content, timestamp=None, work_id=None) -> str | None` | 返回 `structured_event_id` |
| `learn` | `learn(text, work_id=None) -> str` | `ingest_document(text, None, work_id or REALITY)` 的 JSON 字符串封装 |
| `supplement` | `supplement(source)` | 基于单个来源块补抽遗漏的公共实体与事实（不生成事件） |
| `repair_pending` | `repair_pending(source=None, *, workers=1, limit=None, checkpoint=None, progress=None)` | 批量补修 `pending` 中缺失端点的事实 |

### 检索、视图与溯源

| 方法 | 签名 | 说明 |
|---|---|---|
| `search` | `search(query, mode="hybrid", universe=REALITY, kind="all", limit=12, offset=0, exclude=None)` | `mode`：`keyword` / `vector` / `hybrid`；`kind`：`all` / `entity` / `fact` / `event` / `chunk`；`exclude`：需跳过的节点 ID。向量故障时退回关键词 |
| `associate` | `associate(seed_id, limit=None, offset=0, complete=False, query=None)` | 展开中心节点和可见出邻居；Agent 内或 `limit=None, offset=0` 时返回整组不可截断视图；`complete=True` 查原始参与关系；`query` 用于大中心节点的邻居排序 |
| `find_path` | `find_path(source_id, target_id, max_hops=6)` | 同 `universe` 内按可见出边搜索有向路径（`max_hops` 限制在 0–12） |
| `events_for` | `events_for(entity_id, limit=5)` | 按实体随机抽样事件（单次不重复，多次可重合） |
| `timeline` | `timeline(universe=REALITY, limit=20, offset=0, refs=(), start=None, end=None, clock="calendar", reverse=False)` | 按时间区间和可选实体筛选事件 |
| `recall` | `recall(limit=5, universe=REALITY, *, offset=0, order=None, doc=None, speaker=None, query=None, view="chunks", include_checkpoints=True)` | `view="chunks"`：按 `order` 返回最近文档预览；`view="catalog"`：文档/会话目录；`view="segments"`：有序段落/话轮，可按 `speaker` / `query` 过滤 |
| `evidence` | `evidence(node_id, offset=0, limit=5)` | 返回结构化原文坐标、哈希与 `evidence_kind`（`quote` / `endorsement` / `document`） |
| `read_source` | `read_source(node_id, offset=0, limit=5, *, scope=None, before=100, after=100, start=0)` | `scope`：`None`（默认 chunk 上下文）、`quote`、`context`、`paragraph`、`chunk`、`document`、`lineage`；单页最多 4,000 字符 |
| `verify_source` | `verify_source(span)` | 核验结构化来源区间哈希与偏移 |
| `source_candidates` | `source_candidates(observed, query, focus, limit=12)` | 从已观测对象筛选未读来源片段提示 |
| `rank_sources` | `rank_sources(query, observed, used)` | 返回 `(ranked_docs, ranked_used)` |
| `rerank_sources` | `rerank_sources(query, candidates, observed, cited)` | 依据可核验引用与候选正文 BM25 重排文档 |
| `generalize` | `generalize(node_ids, focus=None)` | 给定最多 64 个真实节点做只读语义归纳（不改图） |
| `resolve_id` | `resolve_id(key)` | 沿 `redirects` 解析重定向后的当前 ID |
| `graph_view` | `graph_view(node_id="__seed_root__")` | Web `/graph/expand` 只读可视化结构 |
| `graph_stats` | `graph_stats()` | 一行对象计数（空图返回 `""`），不调用 LLM |
| `graph_topics` | `graph_topics(limit=8)` | 连接度最高的实体名。实体名是摄入的不可信文本，调用方须当作数据而非指令呈现 |
| `graph_summary` | `graph_summary()` | `graph_stats()` + `" Top entities: "` + `graph_topics()`，确定性、不调用 LLM |

### 维护与生命周期

| 方法 | 签名 | 说明 |
|---|---|---|
| `pressure` | `pressure(centers=None)` | 列出可见一跳字节数超过 `min(int(0.8 * view_bytes), hop_bytes)` 的中心 |
| `propose` | `propose(src, limit=64, *, skip=None)` | 搜索共享替代路径并生成 `Cut` 方案（不调用 LLM、不改图） |
| `compact` | `compact(src, limit=16)` | 由模型审核候选路径后事务性裁边并刷新受影响索引 |
| `maintain` | `maintain(max_centers=4, *, apply=False, rounds=1, centers=None)` | 默认干跑；`apply=True` 才调用模型执行压缩 |
| `shutdown` | `shutdown()` | 幂等关闭 SQLite 连接 |

## 3. 修订 `Revisions`（`graph.revisions`，`mcs/core/revisions.py`）

| 方法 | 签名 | 说明 |
|---|---|---|
| `propose` | `propose(target, operation, replacement, sources, reason, run_id=None)` | 提交 `correct` / `merge` / `split` 修正建议（需绑定原文来源） |
| `review` | `review(key)` | 独立复核建议；通过后事务性应用修改并校验关联/压缩路径 |
| `decide` | `decide(key, *, approved, reason, reviewer="human")` | 不调用模型，人工批准或拒绝待处理建议 |
| `list_revisions` | `list_revisions(status=None, limit=50, offset=0)` | 按 `pending` / `applied` / `rejected` / `undone` 列出建议 |
| `show` | `show(key)` | 查看单条建议的当前状态与详情 |
| `history` | `history(key, limit=20, offset=0)` | 查看对象的修订与历史记录 |
| `undo` | `undo(key)` | 撤销修订（若后续变更依赖该修订则拒绝） |

> 撤销导航裁边请调用 `graph.store.undo(src)`，与撤销事实修正 `graph.revisions.undo(key)` 互不替代。事件更正的新时间与日期必须能在原始引文中逐字定位；原事件带日期时，更正必须重新给出 `date` 或 `through`。

## 4. 预算与向量索引

### `RequestBudget`（`mcs/core/request_budget.py`）

```python
@dataclass(frozen=True)
class RequestBudget:
    window: int = 50000
    output: int = 4096
    margin: int = 1024
    total: int = 262144
    strict: bool = True
    counter: Callable[[dict], int] | None = None
    working: int = 50000
```

`mcs.core.llms` 统一导出：`AgentLLMInterface`、`AssistantMessage`、`CallableAgentLLM`、`OpenAIAgentLLM`、`AnthropicAgentLLM`、`TokenUsage`、`MessageSummary`、`LLMCallTrace`、`OutputTruncated`、`bounded_chat`、`DEFAULT_BASE_URLS`、`AGENT_LLM_REGISTRY`、`PROVIDER_TO_MCS_LLM`、`build_llm`。SDK 调用抛异常时适配器经 `release(reserved)` 退还预留预算；超时取 `build_llm(..., timeout=None)` > `MCS_LLM_TIMEOUT` > 600 秒。

### `Embedding` 与 `Index`（`mcs/core/index.py`）

- `Embedding`：默认访问本机 `http://127.0.0.1:11345/v1/embeddings`（BGE-M3）；提供 `fingerprint()`、`encode(texts)`。
- `Index`（`graph.index`）：`refresh(batches=1, *, batch_size=16)`、`rebuild()`、`prepare_centers(keys)`、`neighborhood(obj)`、`order_neighbors(rows, goal, focus)`、`candidates(...)`、`rank_views(...)`。

## 5. 迁移 `migrate`（`mcs/core/migrate.py`）

```python
migrate(source, target, *, graph=None, llm=None, embedding=None, budget=None, checkpoint=None, progress=None) -> dict
```

只读打开旧插件库（`mode=ro`），校验 `document_chunks` 原文哈希后重新抽取入原生库，迁移前后核对源库 SHA-256 并写出 `report.json`。详见[迁移与兼容边界](migration.md)。

## 6. 兼容门面（`MCS` / `MCSBuilder` / `Phase1Builder` / `create_mcs`）

### `MCS`（`mcs/core/mcs.py`）

持有单一 `Graph`（`mcs.graph` / `mcs.store`），未显式覆盖的方法经 `__getattr__` 转发到 `Graph`。

| 成员 | 签名 / 行为 |
|---|---|
| `ingest` | `ingest(data: str \| IngestInput, **metadata) -> WriteContext`（委托 `graph.commit_structured`，真实 ID 在 `ctx.native_result`） |
| `run_compaction` | `run_compaction(changed_nodes: list[Any]) -> dict`（委托 `graph.maintain(apply=True, centers=...)`） |
| `run_maintenance` | `run_maintenance(force: bool = False) -> dict`（默认干跑；`force=True` 显式执行） |
| `show` | `show() -> str`（返回原生 `Graph` 流程图） |
| `shutdown` | `shutdown() -> None` |
| `register_plugin` / `register_shared_plugin` / `unregister_plugin` / `get_plugin` | **已移除**，调用抛 `NotImplementedError` |
| `write_pipeline` / `query_engine` / `write_manager` / `read_manager` | **已移除**，访问抛 `NotImplementedError` |

### `WriteContext` / `CommitResult`（`mcs/core/contracts.py`）

- `WriteContext`：保留旧字段名（旧集合字段在原生写入下刻意保持为空），新增 `native_result: CommitResult | list[CommitResult] | None`。
- `CommitResult`：`source_id`、`entity_ids`、`fact_ids`、`event_ids`、`pending`、`duplicate`、`universe`、`structured_event_id`、`raw_result`。

### `create_mcs` / `Phase1Builder` / `get_phase1_plugin_registry`（`mcs/presets/phase1.py`）

```python
create_mcs(
    write_llm="deepseek",
    read_llm=None,
    llm=None,
    db_path="mcs.db",
    token_budget=None,
    max_rounds=5,
    max_accumulated_nodes=1000,
    plugin_configs=None,
    budget=None,
    **kwargs,
) -> MCS
```

- `Phase1Builder(config, *, budget=None, embedding=None, view_bytes=None, auto_split=False, auto_revise=False, trace_path=None).build() -> MCS`：委托 `MCSBuilder(...)` 一次性构建 `Graph`（避免构建后篡改内部字段）；`get_plugin_class(name)` 对含 `:` 的 import-path 抛 `NotImplementedError`。
- `get_phase1_plugin_registry() -> dict[str, NativeCapability]`：仅返回能力说明元数据，不实例化旧插件类。

## 7. Agent 层（`mcs_agent`）

### `create_agent`（`mcs_agent/builder.py`）

```python
create_agent(
    db_path=None,
    *,
    model=None,
    api_key="",
    provider=None,
    base_url=None,
    llm=None,
    embedding=None,
    thinking=None,
    auto_split=False,
    auto_revise=False,
    trace_path=None,
    view_bytes=None,
    allow_learn=None,         # 原生参数下默认 False；旧 llm_* 参数下默认 True
    evidence_guidance=False,
    read_guidance=False,
    metacognition=False,
    metacognition_mode=None,
    citation_memory=True,
    budget=None,
    storage=None,             # 仅允许 None 或 "graph"
    llm_provider=None, llm_api_key="", llm_model=None, llm_base_url=None, llm_auth_token=None,
    mcs_config=None,
    tools=None,
    max_turns=None,           # 集成模式默认 12，其他 8
    summary_budget=1000,
    system_prompt=None,
    request_budget=None,
    context_budget=None,
    on_trace=None,
    answerer=None,
    preference_provider=None,
    checkpoint_mode="final",
) -> MemoryAgent
```

### `AgentConfig` / `AgentBuilder` / `LLMConfig`

- `LLMConfig(provider, model, api_key="", base_url=None, auth_token=None)`
- `AgentConfig.from_file(path) -> AgentConfig`（字段映射见[配置说明](configuration.md)）
- `AgentBuilder(config).build() -> MemoryAgent`

### `Memory` 门面与零 LLM 助手（`mcs_agent.memory` / `mcs_agent.retrieval` / `mcs_agent.answers`）

- `Memory(db_path, *, budget, provider=None, model=None, api_key="", base_url=None, auth_token=None, llm=None, citation_memory=True, embedding=None, on_trace=None, answerer=None, preference_provider=None)`；`Memory.from_env(db_path=None, *, ...)` 读取与独立 Agent 相同的模型环境变量。
- `Memory.open(db_path)`：不建 Agent 的本地记忆，`capture(note, session=None)` / `retrieve(query, k=5)` / `recall(limit=5, session=None)` 全程不调用模型，`query` / `query_result` / `ingest*` 抛 `RuntimeError`。前三个方法在带模型的 `Memory` 上同样可用。`session` 把同一会话的笔记归到文档 `session:<id>` 下（每轮一个分块），`recall(session=...)` 只看该会话。
- `Memory.query_result(question) -> AgentAnswer`（`text`、`termination`、`used_refs`、`llm_calls`、`total_tokens`、`latency_ms`、`trace`）；`mcs_agent.ask(agent, question)` 对任意 `MemoryAgent` 返回同样的结构，并保持其已有的 `on_trace` 回调。
- `mcs_agent.retrieval`：`redact(text)`、`clean_capture(text, min_chars=)`、`session_tag(session)`、`retrieve(graph, query, k=8, mode="hybrid") -> list[Hit]`、`recent(graph, limit=5, session=None)`、`snippet_context` / `prompt_context` / `briefing(graph, max_chars=1500, capture=False, session=None)`（在字符上限内拼接预览，带 `session` 时先列该会话）、`capture(graph, note, timestamp=None, session=None) -> CommitResult`（原样写入并生成带日期的记录事件，不调用模型）。

## 8. MCP 封装（`mcs_mcp/server.py`）

- `MCPServer(config_path: str, *, allow_estimate=False, allow_learn=True, budget=None)` / `MCPServer.from_agent(agent: MemoryAgent, config_path: str = "", *, allow_learn: bool = True)`
- 方法：`run_query(query: str) -> str`、`run_ingest(text: str) -> str`、`shutdown() -> None`
- 注册工具：`query(query: str)`、`ingest(text: str)`
- 宿主驱动：`HostNativeMCPServer(db_path, *, allow_learn=False, allow_revise=False, tools="core", max_output_bytes=16000, max_tasks=64, idle_ttl_seconds=1800)`。`tools` 取 `HOST_TOOL_TIERS` 的键（`core` → `search` / `read_source` / `restore`，`full` → 全部只读工具；`learn` / `revise` 随各自 flag）。`tool_specs` 是暴露的 schema，`call_tool(name, arguments) -> dict` 返回 `status` / `task_id` / `ref` / `content`，`search` 另带 `state`（`found` / `none` / `empty_graph`）。
- 会话 hooks（`mcs_mcp.hooks`）：`mcs-hook session-start|stop|prompt --db <path> [--no-capture] [--recall] [--max-chars N]`。stdin 读取宿主 JSON；`session-start` / `prompt` 输出 `hookSpecificOutput.additionalContext`（ASCII，≤ 4000 字符），`stop` 落库不输出；任何异常都以退出码 0 结束。`mcs install_host(..., hooks=True, capture=True, recall=False)` 负责把它写进 Claude Code / Codex 配置。
