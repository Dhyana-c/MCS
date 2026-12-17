## MODIFIED Requirements

### Requirement: 记忆工具集（导航 / 时间线视图 / 语义判断 / 概念重组 / 跨 universe）

`MemoryAgent` SHALL 经 `ToolSpec` 注册表（`BUILTIN_TOOLS`）向 LLM 暴露**可配置的**导航 / 时间线视图 / 语义判断 / 概念重组 / 跨 universe / **原文回溯**工具集，**默认 13 个**（learn / search / associate / reason / recall / timeline / generalize / arbitrate / **split** / **merge** / get_cross_universe_edges / **link_cross_universe** / **read_source**），分发到 `MemoryStore` 对应原语；工具集经 `ToolsetConfig` 可启用 / 禁用子集、覆盖参数：

- `learn(text, work_id?)` → `memory.learn`（`work_id` 非空时本次写入归该作品 universe、触发阶段 ③b 作品叙事事件抽取；省略 / None = 现实 universe，默认行为不变）
- `search(query, mode)` → `memory.search`
- `associate(seed_id, limit?)` → `memory.associate`（一跳邻居纯图读，`limit` 截断默认 60；原 `mode="mcs"` 已随读查询管线退役删除）
- `reason(source_id, target_id)` → `memory.find_path`
- `recall(limit, universe?)` → `memory.recall`（`universe` 默认 `__reality__`，限该 universe 事件近期倒排；查作品世界时传作品名，与 timeline 同口径——跨 universe 时间不可比）
- `timeline(universe, limit?)` → `memory.timeline`（叙事时间线：某 universe 事件层按时间**升序**组装的只读虚拟视图、不落图）
- `generalize(node_ids, focus?)` → `memory.generalize`（归纳概括：LLM 概括若干节点的公共上位概念）
- `arbitrate(node_ids, question)` → `memory.arbitrate`（互斥裁决：反查背书事件、LLM 裁决采信方 + 理由）
- `split(node_id, focus?)` → `memory.split_concept`（概念拆分：LLM 判耦合 + 产方案 + 执行改图）
- `merge(node_ids, focus?)` → `memory.merge_concepts`（概念合并：LLM 判同义 + 产方案 + 执行改图）
- `get_cross_universe_edges(node_id, limit?)` → `memory.get_cross_universe_edges`（跨 universe 桥定向查：只读、绕载重，列出对端 universe 不同的关联 / 互斥边）
- `link_cross_universe(source_id, target_id)` → `memory.link_cross_universe`（建跨 universe 概念桥：写图、唯一创建路径，两端 universe 必须不同）
- `read_source(node_id)` → `memory.read_source`（**原文回溯**：读节点 `source_tracking.sources` → 查 `document_chunks.content` 取回来源 chunk 原文。只读、不改图、零 LLM；绕开 lean 归纳丢精度、不冲击核心不变量——原文不入活跃视图常驻、按需调取，详见「read_source 原语（原文回溯）」requirement）

导航 / 判断 / 重组决策权交给 LLM：由 LLM 决定选哪个工具、哪个种子、哪种模式、哪两个节点找路径、**对哪几个节点归纳 / 仲裁 / 拆分 / 合并**、**何时回溯原文核对精确措辞**。`generalize` / `arbitrate` / `read_source` 是**只读**工具（`read_source` 调存储层取原文、不调 MCS LLM 插件、不改图、不触发写 / 守门 / 裂变）；`learn` / `split` / `merge` / `link_cross_universe` 是**写图**工具——`ToolSpec.readonly=False`，自动排除出只读召回（`/recall` 白名单），保"召回 MUST NOT 写图"铁律。**新增写图工具 MUST 标 `readonly=False`**，否则被静默放进只读召回、破坏铁律。

`split` / `merge` 主 LLM 只给 `node_id(s) + focus`，拆分 / 合并方案由专用 purpose（`split` / `merge`）产出、`MemoryStore` 执行（同 `generalize` / `arbitrate` 模式，唯一区别是改图）。

#### Scenario: 默认暴露全部 13 工具

- **WHEN** 构造 agent 时未指定 `ToolsetConfig`（或缺省）
- **THEN** 暴露给 LLM 的工具 schemas MUST 为全部 13 个内置工具（learn / search / associate / reason / recall / timeline / generalize / arbitrate / split / merge / get_cross_universe_edges / link_cross_universe / read_source）

#### Scenario: 分发到 MemoryStore 原语

- **WHEN** LLM 调用任一已启用工具
- **THEN** MUST 经 dispatch 转发到对应 `MemoryStore` 原语（learn / search / associate / find_path / recall / timeline / generalize / arbitrate / split_concept / merge_concepts / get_cross_universe_edges / link_cross_universe / read_source）

#### Scenario: 写图工具标 readonly=False

- **WHEN** 审查 `BUILTIN_TOOLS` 中 `learn` / `split` / `merge` / `link_cross_universe` 的 `ToolSpec`
- **THEN** 四者 `readonly` MUST 为 `False`
- **AND** `READONLY_TOOL_NAMES` MUST NOT 含 `learn` / `split` / `merge` / `link_cross_universe`（只读召回白名单排除它们）
- **AND** `read_source` 的 `readonly` MUST 为 `True`（只读、进只读召回白名单）

#### Scenario: 禁用工具不暴露给 LLM

- **WHEN** `ToolsetConfig.enabled` 排除某工具（如禁用 `split`）
- **THEN** 该工具 MUST NOT 出现在传给 LLM 的 schemas 中
- **AND** LLM 调用该工具名 MUST 返回 `[error] 未知工具：{name}`

#### Scenario: 参数覆盖

- **WHEN** `ToolsetConfig.params` 为某工具指定参数（如 `{"reason": {"max_hops": 8}}` 或 `{"arbitrate": {"events_per_fact": 3}}`，key = 工具名）
- **THEN** dispatch 执行该工具时 MUST 应用覆盖后的参数（而非内置默认值）
- **AND** `params` 与 LLM 入参同名时 MUST 以 `params` 为准（合并口径 `handler(memory, {**llm_args, **params})`）

#### Scenario: learn 工具的 work_id 透传

- **WHEN** LLM 调用 `learn` 工具且 `arguments` 含 `work_id`（如作品文本摄入）
- **THEN** dispatch MUST 经 `memory.learn(text, work_id=work_id)` 透传（非空 → 触发 ③b 作品叙事事件抽取；省略 → 现实 universe 默认行为）
- **AND** `BUILTIN_TOOLS["learn"]` schema 的 `parameters.properties` MUST 含可选 `work_id` 字段（`required` 仍仅 `["text"]`）

#### Scenario: recall 工具的 universe 透传

- **WHEN** LLM 调用 `recall` 工具且 `arguments` 含 `universe`
- **THEN** dispatch MUST 经 `memory.recall(limit, universe)` 透传；省略 `universe` 时默认 `__reality__`
- **AND** `BUILTIN_TOOLS["recall"]` schema 的 `parameters.properties` MUST 含可选 `universe` 字段（`required` 为 `[]`）

#### Scenario: 未知工具

- **WHEN** LLM 调用不在已启用工具表中的工具名
- **THEN** MUST 返回 `[error] 未知工具：{name}`

## ADDED Requirements

### Requirement: read_source 原语（原文回溯）

`MemoryStore.read_source(node_id)` SHALL 经单 worker 线程从归纳事实 / 概念节点按需回溯来源 chunk 原文：①取 `node_id` 对应节点（不存在返回提示、不抛）→ ②读 `extensions.source_tracking.sources`（无来源记录返回提示）→ ③对每个 source 经 `(doc_id, chunk_id)` 查 `document_chunks.content`（去重 `(doc_id, chunk_id)` 对）→ ④单 chunk 超 1500 字截断（保 agent 上下文有界，完整 chunk 仍在表内）→ ⑤返回拼接原文（多 source 以分隔符连接）。`read_source` 为**只读**原语：不调 `add_node` / `add_edge` / `update_node`、不触发写 / 守门 / 裂变、不改图、零 LLM（纯 SQLite 主键查）。

**载重边界**：原文走 `document_chunks`（source 存储表）**非事件节点**——载重命根禁的是「核心反查同 universe 事件」，原文 chunk 是 source 存储且查询走独立表不经事件节点。`read_source` 结果进 agent `context_budget`（由会话折叠 / 预算管），**不入图节点活跃视图**（T 不变量针对图节点活跃视图、工具结果不参与守门估算）。

**用途**：single-hop / 精确措辞 / 原话 / 具体细节题——检索到 lean 归纳事实后，回溯原文核对 gold 措辞（绕开 `extract_concepts` lean 基线丢精度，不冲击核心不变量）。agent 自判相关性，普通作答不必调用。

#### Scenario: 回溯来源 chunk 原文

- **WHEN** 调用 `read_source(node_id)`，节点有 `source_tracking.sources` 且对应 `document_chunks.content` 非空
- **THEN** MUST 经单 worker 线程查 `document_chunks` 返回来源 chunk 原文
- **AND** 多 source MUST 按 `(doc_id, chunk_id)` 去重后拼接返回
- **AND** MUST NOT 调 LLM、MUST NOT 改图

#### Scenario: 单 chunk 超长截断

- **WHEN** 某来源 chunk 原文超 1500 字符
- **THEN** 该 chunk MUST 截断至前 1500 字符 + 截断标注（完整 chunk 仍在 `document_chunks` 表内）
- **AND** 截断 MUST 保 agent 上下文有界

#### Scenario: 原文未存降级（旧库）

- **WHEN** 节点有来源记录但 `document_chunks.content` 为空（旧库未存原文 / content 列为 NULL）
- **THEN** MUST 返回降级提示（如「来源原文未存，需重建图」），MUST NOT 抛异常、MUST NOT 编造原文

#### Scenario: 非 SQLite 存储降级

- **WHEN** 存储层无 `conn`（非 SQLite，如 `InMemoryStore`）
- **THEN** MUST 返回降级提示（如「存储层不支持原文查询」），MUST NOT 抛异常

#### Scenario: 节点不存在 / 无来源记录

- **WHEN** `node_id` 不存在，或节点 `source_tracking.sources` 为空
- **THEN** MUST 返回提示文本（不抛异常、不伪造原文）

#### Scenario: 经 worker 线程只读

- **WHEN** 调用 `read_source`
- **THEN** MUST 经 `ThreadPoolExecutor(max_workers=1)` 单 worker 线程执行
- **AND** MUST 只读 `store.get_node` + `document_chunks` 表，MUST NOT 触发写 / 守门 / 裂变
