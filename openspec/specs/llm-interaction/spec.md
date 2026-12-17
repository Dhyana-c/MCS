# llm-interaction Specification

## Purpose
定义统一 LLM 调用签名 `call(purpose, nodes_in, free_args)` 和固定 purpose 枚举，所有语义 LLM 调用必须经此入口，杜绝厂商 SDK 直接调用。
## Requirements
### Requirement: LLM 调用使用统一签名

The system SHALL define a unified LLM call signature: `call(purpose: str, nodes_in: List[Node], free_args: dict) -> ParsedResult`. ALL semantic LLM calls in MCS — read pipeline, write pipeline, compaction plugins — MUST go through this entry point.

#### Scenario: 接口签名固定

- **WHEN** 实现 LLMInterface
- **THEN** 子类 MUST 提供 `call(purpose, nodes_in, free_args)` 抽象方法；MUST NOT 暴露形如 `check_exists(concept, subgraph: str)` 的特化语义方法

#### Scenario: 旧 7 个语义方法已删除

- **WHEN** 审查 LLMInterface
- **THEN** 旧的 `extract_concepts / check_exists / decide_hub / decide_directions / synthesize / generate_aliases / generate_summary` 这些方法 MUST 全部不再以独立 abstract 方法存在；它们的语义由 `purpose` 参数表达

#### Scenario: 任何外部 LLM 调用都走统一入口

- **WHEN** 插件（如 CompactionPlugin）需要发起 LLM 调用
- **THEN** 它 MUST 通过框架传入的 `llm_caller` 句柄调用统一入口；MUST NOT 直接调用厂商 SDK

---

### Requirement: purpose 枚举固定且与流程位置对应

`purpose` SHALL 为固定命名集合之一。Phase 1 MUST 至少支持：`extract_concepts`、`judge_relations`、`decide_directions`、`decide_hub`、`navigate_hub`、`synthesize`、`gen_aliases`、`gen_summary`、`select_facts_write`。**`arbitrate` purpose 已删除**（原 `LLMArbitrationPlugin` + `arbitrate` prompt bundle 随读查询编排退役——读查询改由记忆 agent 驱动；仲裁功能在 agent 层经 `adjudicate` purpose 表达，见 arbitrate 原语 delta）。**读侧 `select_facts` bundle 已删除**（仅留写侧 `select_facts_write`）。**agent 层 `MemoryStore` 调用的语义判断 purpose（`generalize` / `adjudicate` / `split` / `merge`）同样经统一入口 `call(purpose, nodes_in, free_args)`、注册于 `DEFAULT_PROMPTS`**——其中 `split` / `merge` 为概念拆分 / 合并 purpose，由 agent 工具内部加载节点 + 边后调用、产出结构化方案（`into[]/relation/edges[]` 或 `keep/absorb/merged_content`）；这些 purpose 不在 core 读写管线位置上，但服从同一统一签名、同一「system / template / parser 可覆盖」契约。

> ContextRenderer 的 `_SUMMARY_PURPOSES`（`decide_directions` / `decide_hub` / `navigate_hub` / `extract_concepts`）MUST NOT 含 `arbitrate`（随该 purpose 退役删除）；该集合仍保留——有活跃消费者（非焦点节点 summary 降级）。

#### Scenario: purpose 不含 arbitrate

- **WHEN** 检查 `DEFAULT_PROMPTS` 注册集合与 LLMInterface purpose 枚举
- **THEN** MUST NOT 含 `arbitrate` purpose（随 retire-framework-query-pipeline 退役删除）
- **AND** 仲裁功能 MUST 经 agent 层 `adjudicate` purpose 表达（`mcs_agent/memory.py` `_do_arbitrate` 调 `purpose="adjudicate"`）

#### Scenario: purpose 含 select_facts_write

- **WHEN** 检查 LLMInterface 与文档
- **THEN** `select_facts_write` MUST 被定义为独立 purpose（写路径窄召回）；其渲染 MUST 将候选节点与事实边统一编号平铺为事实条目
- **AND** 读侧 `select_facts` bundle MUST NOT 存在（仅留 `select_facts_write`）

#### Scenario: 未注册 purpose 报错

- **WHEN** 传入未注册 `purpose`
- **THEN** 框架 MUST 抛明确错误，不静默回退

#### Scenario: agent 层 split / merge purpose 经统一入口

- **WHEN** `MemoryStore.split_concept` / `merge_concepts` 调用 LLM
- **THEN** MUST 经统一 `call(purpose="split" | "merge", nodes_in, free_args)` 入口
- **AND** `split` / `merge` MUST 注册于 `DEFAULT_PROMPTS`（system / template / parser 三元组，用户可覆盖）
- **AND** MUST NOT 直接调用厂商 SDK

### Requirement: select_facts 渲染为统一编号的事实条目

`ContextRenderer` SHALL 提供 `render_facts(nodes, edges, purpose="select_facts") -> str`（`purpose` 用于切换边扩展在该渲染下的可见性），将节点（概念 / 命题）与关系边（`关联` / `互斥`）按**单一连续编号**（①②③… 跨节点与边单调递增、节点在前边在后）平铺：节点为 `① name (id=xxx)\n  content`，关系边为 `② 主 — 宾`（**无 label**）。框架 MUST 维护「编号 → 节点 / 边」映射供 parser 回查。关系边渲染 MUST 与 token 估算共用同一函数（铁律一）。`select_facts` prompt MUST 指导 LLM 返回选中编号列表。

#### Scenario: 关系边条目无 label

- **WHEN** 渲染关联边连 `小明` 与命题节点
- **THEN** 输出 MUST 为 `小明 — <命题>` 形式，MUST NOT 含 label

#### Scenario: 估算复用渲染函数

- **WHEN** 估算关系边 token
- **THEN** MUST 调用渲染关系边的同一函数再计 token，MUST NOT 用近似公式

#### Scenario: parser 回查编号

- **WHEN** LLM 返回选中编号
- **THEN** parser MUST 返回编号列表（写侧为 flat `list[int]` 经 `coerce_select_result` 归一为 `SelectFactsResult(result, frontier)`，两者相等；result/frontier 分别进返回集与下一跳 frontier）；框架据编号映射回节点 / 边

---

### Requirement: judge_relations 产命题节点 + 关联边（不产 label）

`judge_relations` prompt MUST 指导 LLM 把关系判定为**建 / 复用命题（事实）节点 + 连 `关联` 边**（谓词落命题节点 `content`），MUST NOT 产出关系 `label`、MUST NOT 按 `relation_model` 分模式。互斥 MUST 表示为两个事实节点间的 `互斥` 边。Decision 的 `edges_to` / `edges_to_names` MUST NOT 含 `label` 字段。

#### Scenario: 关系判定不产 label

- **WHEN** `judge_relations` 判定两节点有关系
- **THEN** 决策 MUST 表达"建 / 并命题节点 + 连关联边"意图，`edges_to` / `edges_to_names` MUST NOT 含 `label`

#### Scenario: 不同方向 / 语义的关系各建命题

- **WHEN** A 与 B 之间有多种关系
- **THEN** 每种关系 MUST 各建一个命题节点（各自 content），MUST NOT 用多 label 边表达

### Requirement: 框架统一序列化节点对象

The framework SHALL serialize `nodes_in: List[Node]` into LLM-readable string via `ContextRenderer.render(nodes_in, purpose) -> str`. Individual LLM implementations MUST NOT serialize Node objects themselves.

#### Scenario: LLM 实现不见 raw Node

- **WHEN** LLMInterface 的实现类（如 DeepSeekLLMPlugin）收到 `call` 调用
- **THEN** 它 MUST 先调用框架提供的 ContextRenderer 完成节点序列化；MUST NOT 直接访问 `node.extensions` 等字段构造 prompt

#### Scenario: 序列化按 purpose 选字段

- **WHEN** ContextRenderer.render(nodes_in, "synthesize")
- **THEN** 渲染结果 MAY 含每个节点的 content + sources（来自 SourceTracking 插件的 render 贡献）

#### Scenario: 序列化按 purpose 退化字段

- **WHEN** ContextRenderer.render(nodes_in, "decide_directions")  且节点是邻居（不是焦点）
- **THEN** 渲染结果 SHOULD 用 summary 而非 full content，控制 prompt 长度

---

### Requirement: 提供 ContextRenderer 取代旧 Serializer

The system SHALL provide `ContextRenderer` (replacing the old `Serializer.serialize(subgraph, mode)`). It MUST accept `(nodes_in, purpose)` instead of `(subgraph, mode)`, and MUST consult `NodeExtensionInterface.render(node, purpose)` for plugin contributions.

#### Scenario: 旧 mode 字符串退役

- **WHEN** 审查 ContextRenderer API
- **THEN** MUST NOT 暴露 `mode = "navigation" | "full"` 这种字符串开关；purpose 直接驱动渲染策略

#### Scenario: get_summary helper 保留

- **WHEN** 检查 ContextRenderer
- **THEN** 它 MUST 仍然提供 `get_summary(node) -> str` 静态方法（读 `node.extensions["summary"]["text"]` fallback 到 `content[:200]`），保证 SummaryPlugin 未启用时优雅降级；这是旧 Serializer 唯一保留的能力

#### Scenario: 节点核心字段始终渲染

- **WHEN** ContextRenderer 渲染任何节点
- **THEN** `node.name` MUST 出现；`node.content` 或 `summary`（按 purpose 决定）二选一 MUST 出现

---

### Requirement: system_prompt / user_template / parser 用户可覆盖

For each `purpose`, the system SHALL allow the user to override three artifacts: the system prompt, the user prompt template (with placeholders for rendered material and free_args), and the result parser. Default implementations MUST be provided for all purposes enumerated in this spec (the Phase-1 9 plus agent-layer generalize/adjudicate/split/merge and merge_content, registered in `DEFAULT_PROMPTS`); 用户不提供覆盖时一切可工作。

#### Scenario: 覆盖 system_prompt

- **WHEN** 用户为 `purpose = synthesize` 提供自定义 system_prompt
- **THEN** 框架 MUST 在调用 LLM 时使用该自定义 prompt；MUST NOT 拼接默认 prompt

#### Scenario: 覆盖 user_template

- **WHEN** 用户为 `purpose = extract_concepts` 提供自定义 user_template
- **THEN** 框架 MUST 用该模板 + 渲染好的 `material` + `free_args` 填充生成 user prompt

#### Scenario: 覆盖 parser

- **WHEN** 用户为 `purpose = judge_relations` 提供自定义 parser
- **THEN** 框架 MUST 用该 parser 处理 LLM 原始输出；MUST NOT 用默认 JSON parser

#### Scenario: 默认实现覆盖所有 purpose

- **WHEN** Phase 1 默认配置加载
- **THEN** 本 spec 枚举的全部 purpose 的 default system_prompt / user_template / parser MUST 全部就位（注册于 `DEFAULT_PROMPTS`）；用户不提供覆盖时一切可工作

---

### Requirement: 厂商适配层只做调用与解析

LLM vendor adapter (e.g., `DeepSeekLLMPlugin`) SHALL implement ONLY the vendor-specific `call(system: str, user: str) -> str` method (raw HTTP/SDK invocation). It MUST NOT contain prompt templates or business semantics. 共享重试机制 MUST 由 `LLMInterface` 基类提供，所有厂商适配器统一覆盖。

#### Scenario: 厂商插件无 prompt 模板

- **WHEN** 审查 `mcs/plugins/llm/deepseek_llm.py`
- **THEN** 它 MUST NOT 含 `EXTRACT_CONCEPTS_PROMPT` 等字符串模板；模板 MUST 全部放在 `mcs/prompts/` 下且由框架装配

#### Scenario: 换厂商不动业务

- **WHEN** 用户把 DeepSeek 换成另一个厂商
- **THEN** 仅需新增/替换厂商适配插件；MUST NOT 改动 9 个 purpose 的模板或 parser；MUST NOT 改动读写流程代码

#### Scenario: 共享重试由基类提供

- **WHEN** 任意厂商适配器的 `_raw_call` 遇到可重试错误（429 rate limit / 网络错误）
- **THEN** `LLMInterface` 基类 MUST 提供指数退避 + jitter 重试机制
- **AND** 所有厂商适配器 MUST 统一使用此共享机制

#### Scenario: 重试参数可配置

- **WHEN** 厂商适配器配置中指定 `max_retries` 和 `base_delay`
- **THEN** 重试机制 MUST 使用配置值
- **AND** 默认 MUST 为 `max_retries=3`, `base_delay=1.0` 秒

#### Scenario: 不可重试错误直接抛出

- **WHEN** LLM 调用失败且错误类型不可重试（如认证失败、请求格式错误）
- **THEN** MUST NOT 重试，直接抛出 `LLMCallError`

---

### Requirement: ConceptDraft 与 DecisionList 通过 free_args 传递，不入接口签名

The data structures `ConceptDraft` (output of `extract_concepts`) and `DecisionList` (output of `judge_relations`) SHALL be transported via `free_args` (input) and parser return value (output) — NOT as separate typed LLMInterface methods.

#### Scenario: 调用形态统一

- **WHEN** 写流程 ③ 调用 LLM
- **THEN** 调用形态 MUST 是 `llm.call(purpose="extract_concepts", nodes_in=related, free_args={"text": processed})`；返回值 MUST 是 `List[ConceptDraft]`（由 parser 转换得到）

#### Scenario: 类型契约在 parser 处保证

- **WHEN** parser 处理 LLM 原始输出
- **THEN** 它 MUST 把字符串解析成对应 purpose 期望的 Python 类型（ConceptDraft 列表 / DecisionList / str / List[str] / 等）；这是类型契约的唯一执行点

---

### Requirement: LLMInterface 提供 count_tokens 方法

`LLMInterface` SHALL 提供 `count_tokens(text: str) -> int` 方法，返回文本的 token 数量估算。默认实现 SHALL 使用 `CalibratedEstimator`（按模型族调整系数）。各 LLM 插件 SHOULD 覆盖为更精确的计数方案（API 端点或 tiktoken）。精确方案不可用时 MUST 静默降级到校准经验式，不抛异常。

#### Scenario: 默认实现使用校准经验式

- **WHEN** `LLMInterface` 子类未覆盖 `count_tokens`
- **THEN** 方法 MUST 使用 `CalibratedEstimator`（按 `_detect_model_family()` 返回的模型族选择系数）进行估算

#### Scenario: 空文本返回零

- **WHEN** 调用 `count_tokens("")` 或 `count_tokens(None)`
- **THEN** MUST 返回 0

#### Scenario: 计数异常降级

- **WHEN** 精确计数方案（API / tiktoken）抛出异常
- **THEN** MUST 静默降级到校准经验式，MUST NOT 抛出异常

---

### Requirement: LLMInterface 提供 context_window_size 属性

`LLMInterface` SHALL 提供 `context_window_size` 只读属性（`int`），返回模型的上下文窗口 token 数。默认实现 SHALL 返回 16000。各 LLM 插件 SHOULD 覆盖为已知模型的实际窗口大小。

#### Scenario: 默认值

- **WHEN** `LLMInterface` 子类未覆盖 `context_window_size`
- **THEN** 属性 MUST 返回 16000

#### Scenario: 插件内映射表

- **WHEN** LLM 插件覆盖了 `context_window_size`
- **THEN** MUST 使用插件内映射表（模型名 → 窗口大小），未知模型回退插件默认值

### Requirement: 默认 prompt 语言跟随

每个 purpose 的默认 prompt（`system` + `template`）MUST 指示 LLM：其生成的自然语言文本（节点 `content` / 概括 / 摘要 / 别名 / 社区 `theme` / `summary` 等）MUST 使用**输入文本或被处理节点的原文语言**，MUST NOT 翻译——即使该实体在通用知识里有其他语言（如中文）的名称，也 MUST 保留原文语言表述。此要求覆盖所有产出自然语言文本的 purpose：`extract_concepts` / `extract_work_events` / `judge_relations` / `decide_hub` / `synthesize` / `gen_aliases` / `gen_summary` / `gen_graph_summary` / `generalize` / `adjudicate` / `split` / `merge` / `merge_content`。

#### Scenario: 知名英文实体不翻译

- **WHEN** `extract_concepts` 处理一段含 `Apple` 的英文文本
- **THEN** 产出节点的 `name`/`content` MUST 为英文（如 `Apple` 及英文描述）
- **AND** MUST NOT 产出 `苹果公司` 或中文描述

#### Scenario: 生成类 prompt 跟随节点语言

- **WHEN** `decide_hub` 处理一个纯英文节点群（中心 + 一跳子节点均为英文）
- **THEN** 产出的社区 `theme` / `summary` MUST 为英文
- **AND** MUST NOT 产出中文 `theme`

#### Scenario: 混合语言逐实体保留原文

- **WHEN** 输入文本同时含中文实体与英文实体
- **THEN** 各实体节点 MUST 按其**原文语言**保留（中文实体中文、英文实体英文）
- **AND** MUST NOT 把英文实体翻译成中文、也不把中文实体翻译成英文

#### Scenario: gen_aliases 示例语言中立

- **WHEN** 审查 `gen_aliases` 的 `USER_TEMPLATE` 示例
- **THEN** 示例 MUST NOT 以中文译名作示范（如 `苹果公司`）
- **AND** MUST 使用不预设单一语言的示例形态

### Requirement: node_class 枚举英中映射

`extract_concepts` / `judge_relations` 的 prompt MUST 将 `node_class` 枚举值暴露为英文 `concept` / `fact`（而非中文 `概念` / `事实`）。对应的 parser MUST 把 `concept` 映射到 `CLASS_CONCEPT`、`fact` 映射到 `CLASS_FACT`，并 MUST **向后兼容**仍接受中文值 `概念` / `事实`（旧库 / 旧调用 / 旧测试不破）。**存储层 `node.node_class` 取值 MUST 不变**（仍为中文常量 `概念` / `事实`）——本次只改 prompt↔LLM 的协议字面值与 parser 翻译，非 BREAKING。

#### Scenario: prompt 暴露英文枚举

- **WHEN** 审查 `extract_concepts` / `judge_relations` 的 `SYSTEM_PROMPT` / `USER_TEMPLATE`
- **THEN** `node_class` 枚举字面值 MUST 为 `concept` / `fact`
- **AND** MUST NOT 为 `概念` / `事实`

#### Scenario: parser 英文值映射到中文常量

- **WHEN** parser 收到 LLM 输出的 `node_class="fact"`
- **THEN** MUST 映射为 `CLASS_FACT`（中文常量 `事实`）存入 `ConceptDraft` / `Decision`

#### Scenario: parser 向后兼容中文值

- **WHEN** parser 收到 LLM 输出的 `node_class="概念"`（中文，旧调用或 LLM 偶发）
- **THEN** MUST 仍接受并映射为 `CLASS_CONCEPT`
- **AND** MUST NOT 报错或回退为默认值而丢失语义

#### Scenario: 存储取值不变

- **WHEN** 节点经 ingest 落盘
- **THEN** `node.node_class` 的存储值 MUST 仍为中文常量（`概念` / `事实`）
- **AND** 既有读路径（载重过滤、`get_relations` 事件边过滤、universe 归属判定等基于 `node_class` 的逻辑）MUST 不受影响

