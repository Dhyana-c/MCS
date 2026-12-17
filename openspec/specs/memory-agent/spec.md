# memory-agent Specification

## Purpose
TBD - created by archiving change memory-agent-skeleton, updated by memory-agent-navigation. Update Purpose after archive.
## Requirements
### Requirement: MemoryStore 单线程包装 MCS

`MemoryStore` SHALL 在单一 worker 线程内构造 MCS 并执行其全部调用（含 `generalize` / `arbitrate` / `split_concept` / `merge_concepts` 的 LLM 调用与改图），规避 MCS 非线程安全与 SQLite 线程亲和。

#### Scenario: 所有 MCS 调用经同一 worker 线程

- **WHEN** 多次并发调用 MemoryStore 的任一原语（learn / search / associate / find_path / recall / generalize / arbitrate / split_concept / merge_concepts）
- **THEN** 每次 MUST 经 `ThreadPoolExecutor(max_workers=1)` 串行执行
- **AND** 调用方线程 MUST NOT 直接触碰 MCS 实例（含 store 与 LLM 插件）

#### Scenario: 原语返回 LLM 可读文本

- **WHEN** 调用任一 MemoryStore 原语
- **THEN** MUST 在 worker 线程内执行对应 MCS 调用并返回 LLM 可读文本（含节点 id）

---

### Requirement: MemoryStore 复用共享渲染纯函数

`MemoryStore` SHALL 复用核心库 `mcs.rendering` 的公开纯函数 `format_ingest_status`（`learn` 渲染）。`associate` 仅保留 **`neighbors` 模式**（默认），SHALL 用 MemoryStore 自有节点列表渲染（含 `[id:...]` 存根、name==content 只写一份口径），MUST NOT 调用任何查询管线。**`render_query_result` 不再被复用**（其唯一调用者 `associate(mode="mcs")` 已删除；`render_query_result` 本身随读查询退役而从 `mcs.rendering` 移除——见 `result-rendering` delta）。MUST NOT 引用任何应用包的内部 / 私有函数。

#### Scenario: learn 渲染复用 format_ingest_status

- **WHEN** `MemoryStore` 渲染 `learn` 结果
- **THEN** MUST 经 `format_ingest_status`（核心库公开纯函数）

#### Scenario: neighbors 模式零管线

- **WHEN** `MemoryStore.associate(seed_id)` 执行（默认 neighbors）
- **THEN** MUST NOT 调用 `mcs.query` / 查询管线，MUST NOT 产生任何 LLM 调用；渲染 MUST 含每个邻居的 `[id:...]` 存根

> 原 "Scenario: mcs 模式渲染复用" REMOVED（mode="mcs" 删除）。

---

### Requirement: MemoryAgent ReAct loop

`MemoryAgent` SHALL 通过 LLM tool calling 执行 ReAct 循环：LLM 返回 `tool_calls` 时执行工具并把结果回灌为 `tool` 消息；无 `tool_calls` 时返回最终答复文本；达到 `max_turns` 回退为兜底文本。**开启 `context_budget` 时，每轮组装 MUST 经会话上下文自治机制**（硬闸 / 折叠 / 预算注入——见「agent 会话上下文自治」requirement）；未开启时行为不变。开启预算时 system prompt SHALL 追加动态预算段。

#### Scenario: 无工具调用直接答复

- **WHEN** LLM 返回无 `tool_calls` 的 assistant 消息
- **THEN** `chat()` MUST 返回该消息的 `content`

#### Scenario: 工具调用结果回灌

- **WHEN** LLM 返回 `tool_calls`
- **THEN** MUST 执行每个工具调用
- **AND** MUST 将结果作为 `tool` 消息（带 `tool_call_id`）追加到消息历史
- **AND** MUST 继续下一轮 LLM 调用

#### Scenario: 达到最大轮次回退

- **WHEN** 循环达到 `max_turns` 仍未给出最终答复
- **THEN** `chat()` MUST 返回兜底文本，MUST NOT 抛出异常
- **AND** 开启 `context_budget` 时 MUST 先尝试一次收尾轮（见「agent 会话上下文自治」）

#### Scenario: 开启预算时组装经自治机制

- **WHEN** `context_budget` 开启且历史含可折叠工具结果
- **THEN** 本轮发送的 messages MUST 为折叠后形态（含存根与预算段）
- **AND** 总量 MUST ≤ `context_budget`

---

### Requirement: agent 会话上下文自治（单一硬 T + 模型自治工作集）

`MemoryAgent` SHALL 支持会话级上下文预算（`context_budget`，默认关闭保存量行为）。开启时：

- **框架硬闸**：每轮组装 messages 前 SHALL 由框架估算总量（估算口径 == 实际发送口径，会话层铁律一），保证 ≤ `context_budget`；MUST NOT 依赖 LLM 自估 token。
- **存根折叠**：距当前 ≥ N 轮且未 pin 的工具结果消息 SHALL 替换为单行存根（工具名 + 参数摘要 + 触达节点 id）；id **窗口级去重**——窗口内首次触达的 id MUST 全文列出，已在早前存根出现的 id 以计数省略；折叠 MUST NOT 丢弃窗口内尚未出现的 id（id 是可逆取回的句柄——被折叠内容可按 id 经 search/associate 取回）。assistant / user 消息 MUST NOT 折叠。
- **重复调用不拦截**：与窗口内存根同工具同参的再次调用 MUST NOT 被拒绝或返回缓存（相关性判断是积累集依赖的——积累/pin 集变化后重看同一节点可得不同判断；且会话中 learn 会改图）；框架 SHALL 在新结果头部标注同参存根编号——"以前看过"作为信号提示，重看与否由模型自决。
- **pin 语义**：模型 MAY 在回复中以固定标记声明 pin / unpin 工具结果；pin 项不被折叠 / 自动逐出。管理决策 MUST 折叠进既有回复，MUST NOT 占用独立轮次；pin 总量 SHALL 有防御性上限（防囤积）。
- **显式终止**：系统提示词 SHALL 约定终止标记（与 pin 同族，如 `FINISH` + `USED: #k`）——模型判断无需再遍历时以该标记收束，终止回复 SHALL 携带最终答案与支撑证据引用（存根编号 / 节点 id）；框架 SHALL 解析并剥离标记后返回答案，将终止类型（`finish` / `implicit` / `finalized` / `forced`）与支撑引用记入 `ChatTrace`。无标记且无工具调用的回复 SHALL 仍被接受为最终答复（记 `implicit`，不为格式合规浪费轮次）。引用提取两级：规范 `USED:` 行优先（显式声明按相关性有序，不掺入散落提及）；无规范行时 SHALL **宽松提取**终止回复中出现的全部 `[id:...]`（按出现序去重）作为支撑引用。
- **收尾轮**：剩余 1 轮时预算段 SHALL 替换为「最后一轮请直接作答」指令；轮次耗尽仍未作答时框架 SHALL 追加**一次**收尾调用（有界 +1，注入「立即交付」硬指令、忽略其中的工具调用）——有内容则剥离标记交付（记 `finalized`）、无内容则保持 forced 兜底文本。MUST NOT 超过一次收尾调用。
- **确定性兜底**：超预算时框架 SHALL 依序：折叠可折叠项 → 逐出最旧未 pin 存根 → 仍超则拒绝注入新工具结果并以 tool 消息告知模型（请换出或收尾）。MUST NOT 静默截断消息中段、MUST NOT 死锁。
- **预算可见**：每轮 SHALL 向 system prompt 注入已用 / 剩余预算与剩余轮次（终止信号——模型据此收尾）。
- **可观测**：每次折叠 / 逐出 / pin 变更 SHALL 记入 `ChatTrace`。

id 台账（visited 节点）SHALL 留在窗口外由框架维护，窗口内仅以存根行体现。

#### Scenario: 硬闸与估算口径一致

- **WHEN** 开启 `context_budget`，多轮工具调用使 messages 总量即将超预算
- **THEN** 框架 MUST 在发送前折叠 / 逐出至 ≤ 预算（估算与实际发送同口径）
- **AND** MUST NOT 要求 LLM 自行估算 token

#### Scenario: 存根折叠保留 id 句柄（窗口级去重）

- **WHEN** 一条 3 轮前的未 pin search 结果（含 12 个节点，其中 3 个已在早前存根出现）被折叠
- **THEN** 其消息 MUST 替换为单行存根：9 个窗口内首见 id 全文列出，3 个已见 id 以计数省略
- **AND** 模型后续 MAY 按 id 经 associate 取回细节（遗忘可逆）

#### Scenario: 重复调用不拦截、标注已见

- **WHEN** 模型对已折叠为存根 #2 的 search 以相同参数再次调用
- **THEN** 框架 MUST 正常执行工具并注入全文结果
- **AND** 结果头部 MUST 标注与存根 #2 同参
- **AND** MUST NOT 返回缓存或拒绝调用

#### Scenario: pin 项不被折叠

- **WHEN** 模型对某工具结果声明 pin，随后数轮探索其他方向
- **THEN** 该结果 MUST 保持全文在上下文中
- **AND** 未 pin 的同期结果 MAY 被折叠

#### Scenario: 收尾轮降级交付

- **WHEN** 开启预算、模型连续 max_turns 轮均返回工具调用
- **THEN** 框架 MUST 追加一次收尾调用（视图含「立即交付」指令）
- **AND** 收尾回复有内容 → 剥离标记后作为最终答复，trace 记 `finalized` 与 USED 引用
- **AND** 收尾回复仍无内容 → 返回 forced 兜底文本，MUST NOT 再次调用

#### Scenario: FINISH 显式收束

- **WHEN** 模型判断探索充分，回复含 FINISH 标记、最终答案与 `USED: #2 #5`
- **THEN** 框架 MUST 结束循环、剥离标记后返回答案
- **AND** `ChatTrace` MUST 记录终止类型 `finish` 与支撑引用
- **AND** 无标记且无工具调用的回复仍 MUST 被接受为最终答复（记 `implicit`）

#### Scenario: 兜底不死锁

- **WHEN** pin 总量已达预算而模型仍发起新工具调用
- **THEN** 框架 MUST 拒绝注入新结果并以 tool 消息告知（请换出 pin 或收尾）
- **AND** MUST NOT 静默截断、MUST NOT 无限循环

#### Scenario: 默认关闭零行为变化

- **WHEN** `context_budget` 未设置（存量调用）
- **THEN** MemoryAgent 行为 MUST 与现状完全一致（不折叠、不注入预算段）

---

### Requirement: 单次工具异常隔离

单次工具调用抛出的异常 SHALL 被隔离为 `[error]` 文本回灌，不中断 ReAct loop。

#### Scenario: 工具异常不毁 loop

- **WHEN** 某次工具调用抛异常
- **THEN** MUST 将异常转为 `[error] {类型}: {信息}` 文本
- **AND** loop MUST 继续执行（不向调用方抛异常）

#### Scenario: 非法 JSON 参数

- **WHEN** 工具调用的 `arguments` 不是合法 JSON
- **THEN** MUST 返回 `[error] 工具参数不是合法 JSON`，不抛异常

---

### Requirement: LLM 调用可注入

`MemoryAgent` SHALL 接受 `AgentLLMInterface`（`chat(messages, tools) -> AssistantMessage`）可注入后端，而非绑定具体 LLM SDK；裸 callable（`llm_call(messages, tools) -> assistant_dict`）经 `CallableAgentLLM` 适配器自动包装，保持既有注入式测试兼容。

#### Scenario: 测试注入裸 callable mock

- **WHEN** 测试构造 `MemoryAgent(memory, scripted_llm_call)`，其中 `scripted_llm_call` 为裸 callable
- **THEN** loop MUST 经 `CallableAgentLLM` 适配使用该 callable，不依赖真实 LLM API

#### Scenario: 注入 AgentLLMInterface 后端

- **WHEN** 注入 `AgentLLMInterface` 子类实例
- **THEN** loop MUST 直接调用其 `chat()`，并把返回的 `AssistantMessage.trace` 计入追踪（替代读取 `assistant_dict["_trace"]`）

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

### Requirement: FastAPI 对话后端

`create_app(agent)` SHALL 提供对话后端：`POST /chat`（`{message}` → `{reply}`）、`GET /health`（`{ok: true}`）、CORS 中间件、静态前端挂载。

#### Scenario: 可注入任意 agent

- **WHEN** 调用 `create_app(fake_agent)`，其中 fake_agent 暴露 `chat(str) -> str`
- **THEN** `/chat` MUST 转发到 `fake_agent.chat` 并返回其结果

#### Scenario: 缺字段请求被拒

- **WHEN** POST `/chat` 未提供 `message` 字段
- **THEN** MUST 返回 422

#### Scenario: agent 异常返回 500

- **WHEN** agent.chat 抛异常
- **THEN** MUST 返回 500，不重抛给测试客户端

#### Scenario: 根路径服务前端

- **WHEN** GET `/`
- **THEN** MUST 返回 `index.html`（content-type 含 text/html）

---

### Requirement: 环境变量构建生产 agent

`build_agent_from_env()` SHALL 从 `MCS_CONFIG`（yaml 路径）、`AGENT_LLM_API_KEY`（必填）、`AGENT_LLM_PROVIDER`（可选，默认 `deepseek`，选 agent chat 后端 provider：deepseek/ollama/claude）、`AGENT_LLM_MODEL`（可选，缺省 `deepseek-chat`）、（可选）`AGENT_LLM_BASE_URL` 构建生产 `MemoryAgent`；缺必填变量时以非零码早失败。

#### Scenario: 缺 MCS_CONFIG 早失败

- **WHEN** 未设 `MCS_CONFIG`
- **THEN** MUST 抛 `SystemExit`（非零）

#### Scenario: 缺 API key 早失败

- **WHEN** 设了 `MCS_CONFIG` 但未设 `AGENT_LLM_API_KEY`
- **THEN** MUST 抛 `SystemExit`（非零）

---

### Requirement: 启动入口

`python -m mcs_agent` SHALL 构建生产 agent 并启动 uvicorn（默认 127.0.0.1:8000）。

#### Scenario: 模块入口可启动

- **WHEN** 执行 `python -m mcs_agent`
- **THEN** MUST 调用 `app.run()`（uvicorn 惰性 import）

---

### Requirement: 导航交给大模型

记忆 agent 的导航决策 SHALL 由 LLM 主导：LLM 经工具组合探索记忆图（search 找入口 → associate 联想扩展 → reason 找路径），而非单次粗粒度查询。

#### Scenario: 多步导航

- **WHEN** 用户提问需多步探索
- **THEN** LLM MAY 在一轮 chat 内连续调用 search → associate → reason
- **AND** 前序工具返回的节点 id MUST 可被后序工具参数引用

---

### Requirement: 系统提示词导航导向

`MemoryAgent` 默认 system_prompt SHALL 指导 LLM 在"直接作答"与"工具探索记忆图"间自主判断，而非无条件调用工具：

- **何时直接回答（不调工具）**：闲聊 / 问候 / 身份询问；通用知识、常识、推理、计算、写作等不依赖个人记忆的内容；自身能力足以准确作答时。
- **何时探索记忆图（调工具）**：仅当问题依赖"已记下来的东西"（用户曾 learn 或图里的事实 / 关系）。
- **探索策略**：search 返回空或 associate 无相关时，最多换 1-2 种切入（如 keyword 失败改 direct），仍无果据实说明"记忆里没有"、不臆造。
- **记忆诚实**：对记忆类问题不臆造；**不假装记得本轮之前的对话**（会话历史将由图内事件节点承载，当前为过渡态）。

导航决策权仍交给 LLM：选哪个工具、哪个种子、哪种模式、哪两个节点均由 LLM 决定。

#### Scenario: 直接答路径有引导

- **WHEN** 构造 `MemoryAgent`
- **THEN** 默认 system_prompt MUST 含"何时直接回答（不调工具）"的判断标准
- **AND** MUST 含"记忆诚实 / 不假装记得上文"的过渡态约束

#### Scenario: 探索路径保留

- **WHEN** 默认 system_prompt 指导探索
- **THEN** MUST 保留 5 工具（learn / search / associate / reason / recall）说明与跨工具 id 引用规则

---

### Requirement: 工具返回携带节点 id

`search` / `associate` / `find_path` 的返回文本 SHALL 包含节点 id，使 LLM 能在后续工具调用中引用具体节点。多 universe 库下，非现实 universe（`universe != __reality__`）节点 SHALL 在 id 后、name 前显式标注 `[universe:xxx]`，使 LLM 能判断 `timeline` 取哪个世界、是否需 `link_cross_universe`（两端 universe 必须不同护栏）；现实 universe（`__reality__`）节点 MUST NOT 标注（避免单 universe 仓库噪音）。

#### Scenario: 返回含 id

- **WHEN** search / associate / find_path 返回节点
- **THEN** 文本 MUST 含可被 LLM 提取的节点 id（如 `[id:...]`）

#### Scenario: 非现实 universe 节点标注归属

- **WHEN** 返回的节点列表含 `universe != __reality__` 的节点
- **THEN** 该节点渲染行 MUST 在 `[id:...]` 后、name 前含 `[universe:xxx]` 标签
- **AND** `universe == __reality__` 的节点渲染行 MUST NOT 含 `[universe:__reality__]`（避免噪音）

---

### Requirement: learn 原语（写入）

`MemoryStore.learn(text, work_id=None)` SHALL 封装 MCS 写管线 `ingest`，返回写入状态摘要。`work_id` 非空时 SHALL 走 `mcs.ingest(IngestInput(content=text, work_id=work_id))`（经 universe 注册表规范化 target_universe、触发阶段 ③b `extract_work_events` 抽取作品纪年叙事事件；摄入行为事件 universe 仍固定 `__reality__`——载重命根）；`work_id` 省略 / None / 空串时 SHALL 走原 `mcs.ingest(text)`（str 归一化 = 现实 universe、时间 now、不触发 ③b，与现状逐字一致）。

#### Scenario: learn 即 ingest

- **WHEN** 调用 `learn(text)`
- **THEN** MUST 在 worker 线程执行 `mcs.ingest(text)` 并返回状态摘要

#### Scenario: learn 透传 work_id 触发 ③b

- **WHEN** 调用 `learn(text, work_id="三国演义")`
- **THEN** MUST 在 worker 线程执行 `mcs.ingest(IngestInput(content=text, work_id="三国演义"))`
- **AND** `ctx.target_universe` MUST 经 universe 注册表规范化为 `"三国演义"`（命中复用 / 未命中新建 universe 元节点）
- **AND** 阶段 ③b `extract_work_events` MUST 被触发（LLM 抽取带纪年的作品叙事事件 → `WorkEventDraft` → 作品 universe 事件节点）
- **AND** 摄入行为事件（阶段 ⓪）的 universe MUST 仍为 `__reality__`（载重命根：摄入行为固定现实）

#### Scenario: work_id 省略 / None / 空串等价默认

- **WHEN** 调用 `learn(text)` / `learn(text, work_id=None)` / `learn(text, work_id="")`
- **THEN** 行为 MUST 逐字一致（走 `mcs.ingest(text)`、`target_universe=__reality__`、不触发 ③b）

---

### Requirement: search 原语（种子搜索）

`MemoryStore.search(query, mode)` SHALL 按 mode 返回种子节点候选：

- `keyword`：经 EntryPlugin 链（jieba 切词 + 字面匹配）定位
- `direct`：返回虚拟根 `__seed_root__` 的层级子节点（顶层 hub），按预算截断
- `vector`：未实现，返回"未实现"提示

#### Scenario: keyword 模式

- **WHEN** `search(query, "keyword")`
- **THEN** MUST 返回种子定位结果（含 id）

#### Scenario: direct 模式

- **WHEN** `search(query, "direct")`
- **THEN** MUST 返回 `__seed_root__` 的层级子节点（含 id）

#### Scenario: vector 模式未实现

- **WHEN** `search(query, "vector")`
- **THEN** MUST 返回"未实现"提示文本，MUST NOT 伪造结果

---

### Requirement: associate 原语（联想扩展）

`MemoryStore.associate(seed_id)` 经 `store.get_relations(seed)` 取种子作任一端的 `关联` / `互斥` 边、渲染**一跳邻居**（纯图读、零 LLM）——相关性判断归 agent 的多轮探索（工具内 MUST NOT 嵌套 BFS / LLM 筛选）。载重双类过滤由 `get_relations` 天然继承。**互斥邻居 SHALL 单列在前**。邻居数按 `limit`（默认 60）截断，超出标注总数与下钻方式。

**`mode` 参数删除**：原 `mode="mcs"`（全管线 BFS）与 `mode="neighbors"` 二选一收敛为**仅 neighbors**——框架读查询编排已退役（见 query-pipeline delta），`mcs` 模式无底层 `mcs.query` 可调。

#### Scenario: neighbors 一跳与截断

- **WHEN** 种子有 80 个去重邻居，`limit=60`
- **THEN** 渲染 MUST 恰含 60 个邻居（互斥端点在前）且标注共 80 个、提示下钻方式

#### Scenario: 载重过滤继承

- **WHEN** 对核心节点做 neighbors associate，图中存在指向它的同 universe 事件背书边
- **THEN** 邻居 MUST NOT 含事件节点（核心侧不反查事件——载重命根）

#### Scenario: seed_id 不存在

- **WHEN** seed_id 在图中不存在
- **THEN** MUST 返回错误提示文本，MUST NOT 抛异常中断

> 原 "Scenario: mcs 模式行为不变" REMOVED。原 "Scenario: hot / random 未实现" 调整为：未实现模式仅剩历史口径，associate 不再接受 `mode` 参数（hot/random 不再暴露）。

### Requirement: find_path 原语（路径搜索）

`MemoryStore.find_path(source_id, target_id)` SHALL 经双向 BFS 在两节点间找最短连通路径，设最大跳数上限；不连通或节点不存在时返回"未找到"文本，不抛异常。

#### Scenario: 连通路径

- **WHEN** 两节点在 max_hops 内连通
- **THEN** MUST 返回路径节点序列（含 id）

#### Scenario: 不连通

- **WHEN** 两节点在 max_hops 内不连通
- **THEN** MUST 返回"未找到路径"文本，MUST NOT 抛异常

#### Scenario: 节点不存在

- **WHEN** source_id 或 target_id 不存在
- **THEN** MUST 返回"节点不存在"文本，MUST NOT 抛异常

---

### Requirement: recall 原语（热点回忆）

`MemoryStore.recall(limit, universe=REALITY_UNIVERSE)` SHALL 返回**指定 universe 内**最近发生的事件：扫该 universe 的 `node_class=事件` 节点（`n.universe == universe`），按 `extensions.event_meta.timestamp` 时间倒排（无 timestamp 者排末尾、`node.id` 作次级键保确定性），**全文渲染**为含节点 id 的 LLM 可读文本（name==content 只写一份、每条附 timestamp；非现实 universe 时行含 `[universe:xxx]` 标签）；该 universe 无事件时返回空提示。排序口径为**纯近期时间线**——事件节点无专门「热度」字段，不掺热度加权。截断为**条数 `limit` 与 token 上界 T 双约束**：逐条判定，达 `limit` 条、或「纳入该条后的完整渲染文本」超 `token_budget.T` 即停（先到先停；对完整文本**整体估算**、含 header 与行间换行符，渲染口径 == 估算口径，禁止分段累加单条 estimate）；唯一例外是**最近 1 条无条件全文返回**（即使其单条就超 T）。recall 为只读原语、不经 LLM、不进核心活跃视图、不触发写 / 守门 / 裂变。

> 单 universe 独立时间轴：默认 `__reality__`（现实近期倒排，ISO timestamp）；查作品世界时调用方传 `universe=作品名`（作品纪年 `timestamp_sort_value`）。跨 universe 时间不可比（现实 epoch≈1.78e9 与作品纪年 200 混排无意义）——recall MUST 严格限单 universe。

#### Scenario: 时间倒排返回最近事件

- **WHEN** 图中存在多个带 `event_meta.timestamp` 的事件节点，调用 `recall(limit)`
- **THEN** MUST 按 `timestamp` 倒序（近期在前）返回，至多 `limit` 条
- **AND** 渲染文本 MUST 含每条事件的节点 id（如 `[id:...]`），可被后续工具引用

#### Scenario: 限 universe 过滤（每 universe 独立时间轴）

- **WHEN** 图中同时存在现实 universe（`__reality__`，ISO timestamp）与作品 universe（数字年纪年 timestamp）的事件节点
- **AND** 调用 `recall(limit)` 不传 `universe` 或传 `universe=__reality__`
- **THEN** MUST 仅返回 `universe == __reality__` 的事件
- **AND** MUST NOT 含作品 universe 事件（防 ISO epoch 与数字年纪年混排）

#### Scenario: 显式 universe 取作品世界

- **WHEN** 调用 `recall(limit, universe="三国演义")`
- **THEN** MUST 仅返回 `universe == "三国演义"` 的事件
- **AND** MUST NOT 含现实或其他作品 universe 事件

#### Scenario: 无 timestamp 排末尾

- **WHEN** 部分事件节点无 `event_meta.timestamp`
- **THEN** 这些事件 MUST 排在有 timestamp 的事件之后（末尾）

#### Scenario: limit 截断

- **WHEN** 事件数超过 `limit`
- **THEN** MUST 仅返回 `limit` 条（最近的那批）

#### Scenario: token 预算截断（不超 T）

- **WHEN** 纳入下一条后的完整渲染文本 token 将超过 `token_budget.T`
- **THEN** MUST 停止纳入更早事件，返回的渲染文本总 token MUST ≤ T
- **AND** 截断 MUST 为 `limit` 与 T 双上界、先到先停

#### Scenario: 单条超 T 至少返回最近 1 条

- **WHEN** 最近一条事件全文渲染就超过 T
- **THEN** MUST 仍完整返回该最近 1 条（全文、不截断正文、不返回空）
- **AND** 其余更早事件 MUST 严格受 T 约束

#### Scenario: 同 timestamp 确定性次序

- **WHEN** 多个事件 `timestamp` 相同
- **THEN** 其相对次序 MUST 确定（不依赖存储遍历顺序），便于测试稳定

#### Scenario: 无事件返回空提示

- **WHEN** 该 universe 无任何 `node_class=事件` 节点
- **THEN** MUST 返回空提示文本，MUST NOT 伪造事件、MUST NOT 跨 universe 拉事件凑数

#### Scenario: 经 worker 线程只读

- **WHEN** 调用 `recall`
- **THEN** MUST 经 `ThreadPoolExecutor(max_workers=1)` 单 worker 线程执行
- **AND** MUST 只读 `store.get_nodes_by_class(CLASS_EVENT)` 后按 `n.universe == universe` 过滤，MUST NOT 触发写 / 守门 / 裂变

---

### Requirement: QueryEngine.locate_seeds 公共薄方法

`QueryEngine` SHALL 提供公共方法 `locate_seeds(query) -> list[Node]`，薄封装现有种子定位逻辑，供 MemoryStore.search 复用，不改现有 query 行为。

#### Scenario: locate_seeds 等价内部种子定位

- **WHEN** 调用 `locate_seeds(query)`
- **THEN** 结果 MUST 与现有 `_locate_seeds` 一致
- **AND** 现有 `query()` 行为 MUST NOT 改变

---

### Requirement: agent 独立成顶层包 mcs_agent

记忆 agent 应用 SHALL 作为独立顶层 Python 包 `mcs_agent`（位于项目根，与 `mcs/` 平级），而非 `mcs` 的子包，为将来分开打包做准备。`mcs_agent` 单向依赖 `mcs`（agent 使用 MCS 能力，MCS 核心不依赖 agent）。

#### Scenario: 包路径与 import

- **WHEN** 引用 agent 模块
- **THEN** import 路径 MUST 为 `mcs_agent.*`（如 `mcs_agent.app`、`mcs_agent.loop`）
- **AND** MUST NOT 再从 `mcs.agent.*` 导入

#### Scenario: 对 mcs 的单向依赖

- **WHEN** `mcs_agent` 内部引用 MCS 能力
- **THEN** MAY 从 `mcs.*` 导入（如 `mcs.presets`、`mcs.entities`）
- **AND** `mcs` 核心包 MUST NOT 导入 `mcs_agent`

---

### Requirement: 图级摘要注入 agent system prompt

`MemoryAgent.chat()` SHALL 在每轮对话开头取最新图级摘要（`MemoryStore.graph_summary()`）并注入 system prompt 的「当前记忆图主题」段，使 LLM 能据图主题判断问题是否可能属于记忆范围。注入前 SHALL 对摘要做 ≤ `summary_budget`（MemoryAgent 构造参数，字符预算，默认 1000）校验 / 截断（防归纳超标进入上下文）。摘要为空时该段降级为占位（如"(尚未生成)"），路由按其余规则工作。

#### Scenario: 每轮注入最新摘要

- **WHEN** 调用 `chat(msg)` 且图级摘要非空
- **THEN** messages 的 system 内容 MUST 含当前摘要文本

#### Scenario: 空摘要降级

- **WHEN** 图级摘要为空（尚未生成）
- **THEN** system 的主题段 MUST 降级为占位，MUST NOT 抛异常

#### Scenario: 超标摘要截断

- **WHEN** 取得的摘要字符数超 `summary_budget`
- **THEN** 注入前 MUST 截断至 ≤ 该字符预算

---

### Requirement: MemoryStore.graph_summary 原语

`MemoryStore.graph_summary() -> str` SHALL 经单 worker 线程读图级 meta（`get_graph_meta("graph_summary")`），返回摘要文本；无摘要返回空串。调用方线程 MUST NOT 直接读 store（线程安全铁律，同其他原语）。

#### Scenario: 取摘要

- **WHEN** 图级 meta 含摘要
- **THEN** `graph_summary()` MUST 返回该文本

#### Scenario: 无摘要返回空串

- **WHEN** 图级 meta 无 "graph_summary" key
- **THEN** `graph_summary()` MUST 返回 ""

#### Scenario: 经 worker 线程

- **WHEN** 调用 `graph_summary()`
- **THEN** MUST 经 `ThreadPoolExecutor(max_workers=1)` 执行（同其他原语）

### Requirement: AgentConfig / AgentBuilder / create_agent 构造体系

`mcs_agent` SHALL 提供编程式与 YAML 双路径构造记忆 agent：`AgentConfig` 数据对象、`AgentBuilder(config).build() -> MemoryAgent`、`create_agent(...)` 工厂、`AgentConfig.from_file(path) -> AgentConfig`。`build()` 返回 `MemoryAgent`（**不**返回 FastAPI app；`create_app(agent)` 仍是独立一层）。**统一 LLM**：单一 `LLMConfig`（provider/model/api_key/base_url/auth_token）同时驱动 agent 的 chat LLM 与 MCS 的 write/read LLM（provider 键映射两侧；`auth_token` 仅 claude 用，Bearer 授权）；`mcs_config`（完整 MCSConfig）作逃逸口优先（想给 MCS 配不同 LLM 时）。

#### Scenario: 工厂编程式构建可用 agent

- **WHEN** 调用 `create_agent(db_path=..., llm_provider="deepseek", llm_api_key=..., llm_model=...)`（单一 LLM 配置）
- **THEN** MUST 返回可调 `chat()` 且 `learn`/`associate` 可用的 `MemoryAgent`（agent 与 MCS 共用此 LLM），无需 YAML、无需环境变量

#### Scenario: YAML 构造

- **WHEN** `AgentConfig.from_file("agent.yaml")` 后经 `AgentBuilder(config).build()`
- **THEN** MUST 返回按 YAML 配置构建的 `MemoryAgent`（YAML 承载统一 `llm` 配置）

#### Scenario: builder 产物为 agent 而非 app

- **WHEN** 调用 `AgentBuilder(config).build()`
- **THEN** 返回值 MUST 为 `MemoryAgent` 实例，MUST NOT 为 FastAPI app

#### Scenario: db_path 指向已有图谱

- **WHEN** `create_agent(db_path="existing.db", llm_provider=..., llm_api_key=..., ...)` 指向一个已有数据的 SQLite 图
- **THEN** 构建的 agent 的 `MemoryStore` MUST 加载该 db 的已有图数据（经 `Phase1Builder` + `SQLiteStore`，不重建空图）

#### Scenario: 缺图谱来源早失败

- **WHEN** `AgentConfig` 既无 `mcs_config` 也无 `db_path`
- **THEN** `build()` MUST 抛清晰错误（非静默空图）

#### Scenario: 缺 LLM 早失败

- **WHEN** `AgentConfig` 无 `llm`（不论 `mcs_config` 有无——含"只给 `mcs_config` 不给 `llm`"）
- **THEN** `build()` MUST 抛清晰错误（agent chat 无 LLM 后端；`mcs_config` 的 LLM 无 tool-calling、不能作 agent chat 后端），MUST NOT 静默产出 `chat()` 即崩的 agent

#### Scenario: mcs_config 逃逸口

- **WHEN** 同时给 `llm`（agent 用）与 `mcs_config`（MCS 用，含不同 LLM）
- **THEN** agent chat LLM MUST 取自 `llm`，MCS write/read LLM MUST 取自 `mcs_config`

---

### Requirement: AgentLLMInterface 可插拔 LLM 后端

`mcs_agent` SHALL 提供 `AgentLLMInterface` ABC（`chat(messages, tools) -> AssistantMessage`）+ **provider 键**注册表 `AGENT_LLM_REGISTRY`，按 `LLMConfig.provider` 选择后端；同一 provider 键同时映射 MCS 插件（`PROVIDER_TO_MCS_LLM`），实现统一 LLM 配置。**统一 provider 集 = agent adapter ∩ MCS 插件 = `{deepseek, ollama, claude}`**；官方 openai 无 MCS 插件、不作统一 provider 键。`AssistantMessage` 含 `content` / `tool_calls` / `trace`（一等 trace，替代 dict `_trace` 键 hack）。内置 `OpenAIAgentLLM`（openai 兼容，覆盖 deepseek / ollama）与 `AnthropicAgentLLM`（原生 claude；`LLMConfig.auth_token` 支持 Bearer 授权，agent 侧与 MCS `claude_llm` 同源种入）。内部消息 / 工具格式以 openai chat-completions 为 lingua franca。

#### Scenario: 选 deepseek / ollama（openai 兼容）

- **WHEN** `llm.provider="deepseek"` 或 `"ollama"`
- **THEN** MUST 用 `OpenAIAgentLLM`（按 provider 默认 base_url），`chat()` 返回含 `content` / `tool_calls` / `trace` 的 `AssistantMessage`
- **AND** 同一 provider MUST 经 `PROVIDER_TO_MCS_LLM` 映射到对应 MCS 插件（deepseek / ollama）

#### Scenario: 选 claude（anthropic 原生）

- **WHEN** `llm.provider="claude"`
- **THEN** MUST 用 `AnthropicAgentLLM`（原生 claude）
- **AND** 未安装 `anthropic` 依赖时 MUST 抛清晰错误（不影响 openai-compat 后端可用性）

#### Scenario: claude 用 auth_token（Bearer）

- **WHEN** `llm.provider="claude"` 且给 `llm.auth_token`
- **THEN** agent 侧 `AnthropicAgentLLM` MUST 用 `auth_token`（Bearer）授权
- **AND** MCS 侧 `claude_llm` 插件配置 MUST 同时种入 `auth_token`（claude_llm `auth_token` 优先于 `api_key`）

#### Scenario: trace 为一等字段

- **WHEN** 任一后端 `chat()` 返回
- **THEN** `AssistantMessage.trace` MUST 含 token 用量 / 延迟 / 工具名（`LLMCallTrace`），MUST NOT 依赖 dict `_trace` 键

#### Scenario: 未知 provider 早失败

- **WHEN** `llm.provider` 不在 `AGENT_LLM_REGISTRY`
- **THEN** 构建时 MUST 抛清晰错误，不静默回退

### Requirement: generalize 原语（归纳概括）

`MemoryStore.generalize(node_ids, focus=None)` SHALL 经单 worker 线程取 `node_ids` 对应节点 → 渲染为喂 LLM 的 material（name==content 只写一份、带 id，复用 `_render_nodes` 口径）→ 经 `generalize` purpose 调 MCS 的 LLM 插件（`read_manager.get_all(PluginType.LLM)` 取实例、`plugin.call(purpose, nodes_in, free_args)`）概括**公共上位概念** → 返回 LLM 文本结论。`focus` 为可选聚焦语境、并入 prompt。`generalize` 为**只读**原语：不调 `add_node` / `add_edge` / `update_node`、不触发写 / 守门 / 裂变、不改图。**输入素材 T 有界**：渲染后的 material 若超 `token_budget.T`，MUST 按序丢尾节点至 ≤ T（对完整 material 文本整体估算、估算口径 == 渲染口径、禁止分段累加单行 estimate）。**material MUST 经 `free_args["material"]` 显式传给 `plugin.call`**（估算与投喂同源）；MUST NOT 仅传 `nodes_in` 而依赖 `LLMInterface.call` 内部 `ContextRenderer.render(nodes, "generalize")` 自渲染——后者格式不同且附加 NODE_EXTENSION 片段，会使「截断估算串 ≠ 实际投喂串」、可能反超 T。

#### Scenario: 概括多节点共性

- **WHEN** 传入多个存在的节点 id
- **THEN** MUST 经 `generalize` purpose 调 LLM，返回概括其公共上位概念 / 共性的文本
- **AND** MUST 经单 worker 线程执行、不改图

#### Scenario: 节点不存在

- **WHEN** `node_ids` 含不存在的 id
- **THEN** 不存在的 id MUST 被跳过（不抛异常）；全部不存在时 MUST 返回提示文本（MUST NOT 伪造结论）

#### Scenario: 空入参

- **WHEN** `node_ids` 为空
- **THEN** MUST 返回提示文本（MUST NOT 调 LLM、MUST NOT 伪造结论）

#### Scenario: 输入素材 T 有界

- **WHEN** 渲染后的 material token 超过 `token_budget.T`
- **THEN** MUST 按序丢尾节点截断至 ≤ T
- **AND** 截断 MUST 对完整 material 文本整体估算（估算口径 == 渲染口径）

#### Scenario: LLM 解析失败隔离

- **WHEN** LLM 返回无法解析为 `generalize` 结果
- **THEN** 异常 MUST 经 `_dispatch` 隔离为 `[error]` 文本回灌（同既有「单次工具异常隔离」），loop 不崩

#### Scenario: 经 worker 线程只读

- **WHEN** 调用 `generalize`
- **THEN** MUST 经 `ThreadPoolExecutor(max_workers=1)` 单 worker 线程执行
- **AND** MUST 只读 `store.get_node` + LLM 插件，MUST NOT 触发写 / 守门 / 裂变

---

### Requirement: arbitrate 原语（互斥裁决）

`MemoryStore.arbitrate(node_ids, question)` SHALL 经单 worker 线程对给定**互斥事实**做只读裁决：①取 `node_ids` 对应事实节点 → ②对每个事实经 `store.get_related_events(fact_id, universe=U, limit=K)` **定向反查**其背书事件（`U` 取互斥事实同 universe——invariant，派生自首事实 `facts[0].universe`；任一事实跨 universe 发 warning 仍按首事实 universe 反查；时间倒排、绕载重规则、取最近 K 条、K 可经 `ToolsetConfig.params["arbitrate"]["events_per_fact"]` 覆盖）→ ③**自建装配**「各事实全文 + 其背书事件行」material（事件复用**行级** `_render_event_line` 口径、带 timestamp；MUST NOT 套整函数 `_render_events`——其 recall 专属 header 对每事实重复将语义错位）→ ④**素材 T 有界截断**（守门）→ ⑤经 `adjudicate` purpose 调 MCS 的 LLM 插件裁决**采信方 + 理由**（material 经 `free_args["material"]` 显式传）→ ⑥过滤幻觉 id（只保留传入事实 id）→ 返回「采信 [id:...] + 理由」文本。`arbitrate` 为**只读**原语：不改图、不写裁决结果、不触发写 / 守门 / 裂变。

#### Scenario: 裁决互斥事实返回采纳方与理由

- **WHEN** 传入多个互斥事实 id + 问题
- **THEN** MUST 反查各事实背书事件、经 `adjudicate` purpose 调 LLM，返回「采信哪个事实 + 理由」文本
- **AND** 返回文本 MUST 含被采信事实的节点 id（如 `[id:...]`）

#### Scenario: 反查背书事件限同 universe

- **WHEN** 裁决某互斥事实
- **THEN** MUST 经 `store.get_related_events(fact_id, universe=U, limit=K)` 取该事实的背书事件（`U = facts[0].universe`、时间倒排、最近 K 条）
- **AND** 反查事件 MUST 限同 universe（MUST NOT 含跨 universe 事件进裁决 material——保载重命根 / 单 universe 时间轴封闭）
- **AND** 事件素材 MUST 含 timestamp、复用行级 `_render_event_line` 渲染口径（MUST NOT 套整函数 `_render_events`，见 requirement 正文 ③）

#### Scenario: 跨 universe 事实 warning 仍按首事实反查

- **WHEN** 传入的事实 `node_ids` 中存在 `universe != facts[0].universe` 的成员（互斥前提已破）
- **THEN** MUST 发 warning、仍按首事实 universe 反查事件（MUST NOT 抛异常、MUST NOT 拒整个裁决）

#### Scenario: 无背书事件仍可裁决

- **WHEN** 某事实无背书事件（`get_related_events` 返回空）
- **THEN** MUST 仅据事实本身裁决（不抛、不伪造事件）

#### Scenario: 事件过多 T 截断（守门，多事实公平）

- **WHEN** 「事实 + 事件」完整 material token 超过 `token_budget.T`
- **THEN** MUST 按**轮转保底**逐条丢事件至 material ≤ T：每轮在「当前剩余事件数最多的事实」里丢其**最旧一条**（并列取 id 序最大者），且**每事实至少保留 1 条事件**，直至各事实均剩 1 条后方继续轮转丢至 0 条
- **AND** MUST NOT 单纯按全局时间戳丢更旧事件（会把某事实事件全削光、致证据失衡与裁决偏置）
- **AND** 截断 MUST 对完整 material 文本整体估算（估算口径 == 渲染口径，禁止分段累加单行 estimate）
- **AND** 事实本身（零事件）超 T 时仍 MUST 至少渲染所有事实全文（裁决核心是判事实）

#### Scenario: 幻觉 id 过滤

- **WHEN** LLM 返回的采纳 id 不在传入事实 id 集合内
- **THEN** 该 id MUST 被过滤掉（MUST NOT 把图中不相关 / 不存在的节点当成采纳方）

#### Scenario: 采纳 id 全被过滤（无有效采纳方）

- **WHEN** LLM 返回的采纳 id 经过滤后为空（全是幻觉 / 不存在 id）
- **THEN** MUST 仍返回 LLM 的理由文本 + 明示「无有效采纳方」（MUST NOT 抛异常、MUST NOT 把图中不相关节点伪造为采纳方）

#### Scenario: 事实节点不存在

- **WHEN** `node_ids` 含不存在的事实 id
- **THEN** 不存在的 id MUST 被跳过（不抛）；全部不存在时 MUST 返回提示文本（MUST NOT 伪造裁决）

#### Scenario: 经 worker 线程只读

- **WHEN** 调用 `arbitrate`
- **THEN** MUST 经 `ThreadPoolExecutor(max_workers=1)` 单 worker 线程执行
- **AND** MUST 只读 `store.get_node` / `get_related_events` + LLM 插件，MUST NOT 触发写 / 守门 / 裂变、MUST NOT 把裁决结果写回图

---

### Requirement: split 原语（概念拆分）

`MemoryStore.split_concept(node_id, focus=None)` SHALL 经单 worker 线程拆分一个**粒度耦合**的概念节点：①取 `node_id` 对应节点（不存在返回提示、不抛）→ ②加载其全部原边（`get_relations` 取 `关联` / `互斥`；`get_related_events` 取事件背书）→ ③自建 material（节点 content + 原边含对端 name，**不截断**——T 约束查询活跃视图 / 累积预算、非 LLM 单次 context，全部原边远在 context 内，截断会丢边、破坏后续边全覆盖校验）→ ④经 `split` purpose 调 MCS 的 LLM 插件判定**是否耦合了多个语义中心**、产出方案（`into[]` 产物 + `relation`（`is_a` / `none`）+ `edges[]` 每条原边归属）；未耦合返回 `action=noop` → ⑤`parse` 校验（`into` 非空、`edges` **覆盖全部原边**、跨关系边由 `role=fact` 产物承接）→ ⑥**原子执行**（`store.snapshot()` → 建 / 改 / 删 node+edge → 失败 `restore`）→ ⑦事件背书边自动迁 `target` 到 `parent`（不交 LLM）→ ⑧经 `self._mcs.run_compaction(产物节点)` 过守门（split 减扇出几乎必过）→ 返回结果文本。`split` 为**写图**原语：组合 store 已有 `add/delete/update` 原语，不动 core schema / 管线 / 铁律。

`delete_node` 连带删关联边——故删原节点前 MUST 先把该迁的边迁走（按 `edges[]` 归属改端点指向产物）。`split` 仅拆**概念节点**（事实带互斥/背书、事件/source 规则入库，拆它们破坏语义——非概念节点拒拆、不调 LLM）。`split` / `merge` 是 agent **显式写操作**（同 `learn`），**不在聚类 fanout 铁律适用范围**（铁律管自动裂变不波及关系边；显式写操作的边重分合法）。组织层级语义：原节点若为 hub（组织中心），parent 产物继承 `hub` 标记；下钻成员的层级由守门 `decide_hub` 重判。

#### Scenario: 拆分类别-特化耦合（is_a）

- **WHEN** 节点 content 把大类与某特化耦合（如"按摩"主要讲泰式特点），调用 `split_concept`
- **THEN** MUST 经 `split` purpose 判出耦合、产出 `relation=is_a` 的拆分方案（如"按摩"parent + "泰式按摩"child）
- **AND** MUST 原子执行：原节点删除、产物节点建立、原边按归属迁移到产物、产物间连 `关联`
- **AND** 返回文本 MUST 含产物节点 id

#### Scenario: 拆分多实体误并（none）

- **WHEN** 节点 content 是多个独立实体被误并（如"小明和小红"），调用 `split_concept`
- **THEN** MUST 产出 `relation=none` 的拆分方案（如"小明" + "小红"，平级、无 is_a）
- **AND** 跨两实体关系的原边（如"两人是夫妻"）MUST 由 `role=fact` 产物承接（谓词落其 content、连两端）

#### Scenario: noop 复核（专用 prompt 判未耦合）

- **WHEN** 专用 prompt 复核后判定节点未耦合多个语义中心（content 自洽）
- **THEN** MUST 返回 `action=noop`、**不执行任何改图**、返回提示文本

#### Scenario: 漏边降级（执行侧透明挂 parent）

- **WHEN** `split` purpose 返回的 `edges[]` 未覆盖全部原边（LLM 偶发漏指某些原边归属）
- **THEN** `_do_split` 执行侧 MUST 把漏指的原边透明挂到 `parent`（无 parent 则首个非 fact 产物）
- **AND** 返回文本 MUST 列出"暂挂"提示（哪些对端的边、暂挂到哪个产物）
- **AND** MUST NOT 抛异常、MUST NOT 拒绝执行（降级优于拒绝：LLM 偶发漏指仍完成拆分，归属下一轮可修）

#### Scenario: 原子回滚

- **WHEN** split 执行过程中任一步失败（如 `add_node` 抛异常）
- **THEN** MUST 经 `store.snapshot()` / `restore()` 回到操作前状态
- **AND** 图 MUST 无部分修改残留（无半拆分节点、无悬空边）

#### Scenario: 事件背书边自动迁移

- **WHEN** 原节点被事件背书（有事件 → 原节点的 `关联` 边）
- **THEN** 这些事件背书边的 `target` MUST 自动迁移到 `parent`（无 parent 则首个非 fact 产物），MUST NOT 交 LLM 决定、MUST NOT 随 `delete_node` 丢失

#### Scenario: 节点不存在

- **WHEN** `node_id` 在图中不存在
- **THEN** MUST 返回提示文本（MUST NOT 抛异常、MUST NOT 调 LLM）

#### Scenario: 经 worker 线程写图

- **WHEN** 调用 `split_concept`
- **THEN** MUST 经 `ThreadPoolExecutor(max_workers=1)` 单 worker 线程执行
- **AND** MUST 经 store 的 `add/delete/update` 原语改图、再经 `self._mcs.run_compaction(changed)` 过守门
- **AND** `split` 工具的 `readonly` MUST 为 `False`（不进只读召回白名单）

---

### Requirement: merge 原语（概念合并）

`MemoryStore.merge_concepts(node_ids, focus=None)` SHALL 经单 worker 线程合并若干**本就同一个**的节点：①取 `node_ids` 对应节点（不存在的跳过、全空返回提示）→ ②自建 material（各节点 content + 对端，**不截断**——同 split，T 非 LLM 单次 context 约束）→ ③经 `merge` purpose 调 MCS 的 LLM 插件判定**是否同义 / 重复**、产出方案（`keep` 保留、`absorb[]` 吸收删除、`merged_content`、`aliases_to_add`）；非同义返回 `action=noop` → ④**互斥安全闸**：`keep` 与任一 `absorb` 间若有 `互斥` 边，MUST 拒绝合并（塌缩矛盾）→ ⑤`parse` 校验（`keep` / `absorb` 均在传入 id 集合内、`keep` 不在 `absorb` 中）→ ⑥**原子执行**（`snapshot` → absorb 的关联 / 互斥 / 事件背书边迁向 `keep`、`absorb.name`/`aliases` 并入 `keep.aliases`、absorb 的 `hub` 标记继承到 `keep`、删 absorb 节点 → 失败 `restore`）→ ⑦经 `self._mcs.run_compaction(keep 节点)` 过守门（merge 增扇出，可能触发 `decide_hub` 裂变，由守门既有机制兜）→ 返回结果文本。互斥禁合三闸：`keep`↔`absorb` 互斥（塌缩）、`absorb`↔`absorb` 互斥（塌缩）、`absorb` 带互斥边且 `keep` 非 fact（无法承接、会丢互斥关系）。`merge` 为**写图**原语。不复用 `judge_relations` 的 merge（写入期对齐口径与 agent 手动合并不同）。

#### Scenario: 合并同义节点

- **WHEN** 传入多个同义 / 重复节点 id（如"苹果公司"与"Apple Inc."），调用 `merge_concepts`
- **THEN** MUST 经 `merge` purpose 判同义、产出 `keep` / `absorb` 方案
- **AND** MUST 原子执行：absorb 的边迁向 keep、aliases 并入 keep、absorb 节点删除
- **AND** 返回文本 MUST 含 keep 节点 id

#### Scenario: 互斥禁合（安全闸）

- **WHEN** `keep` 与某 `absorb` 之间存在 `互斥` 边（合并会塌缩矛盾）
- **THEN** 专用 prompt MUST 返回 `action=noop` 并说明；即便 prompt 漏判，机制层执行前 MUST 再扫互斥边、命中即拒绝、不执行改图

#### Scenario: noop（非同义）

- **WHEN** 专用 prompt 判定节点非同义（如同名异义"苹果"水果 vs 公司）
- **THEN** MUST 返回 `action=noop`、不执行改图、返回提示文本

#### Scenario: 增扇出守门

- **WHEN** merge 后 `keep` 的**层级 fanout**（下钻成员视图）超过 `token_budget.T`
- **THEN** MUST 经 `self._mcs.run_compaction(changed)` 过守门（可能触发 `decide_hub` 裂变收敛）
- **AND** 守门只兜**层级 fanout**（`_hierarchy_over_budget`，不含关系边 token）；merge 增的关系边使关系侧超 T 时，由查询渲染期 Phase 2 priority 截断兜（宪法：关系侧不聚类）
- **AND** 守门 / 裂变由 core 写路径既有机制兜，merge 不特殊处理

#### Scenario: 原子回滚

- **WHEN** merge 执行过程中任一步失败
- **THEN** MUST 经 `snapshot` / `restore` 回到操作前状态、无部分修改残留

#### Scenario: 别名收口

- **WHEN** absorb 节点有 `name` / `aliases`
- **THEN** 这些 MUST 并入 `keep.aliases`（异名收口），不丢失

#### Scenario: 节点不存在

- **WHEN** `node_ids` 含不存在的 id
- **THEN** 不存在的 id MUST 被跳过（不抛）；全部不存在或仅 1 个有效时 MUST 返回提示文本（MUST NOT 调 LLM、MUST NOT 改图）

#### Scenario: 经 worker 线程写图

- **WHEN** 调用 `merge_concepts`
- **THEN** MUST 经 `ThreadPoolExecutor(max_workers=1)` 单 worker 线程执行
- **AND** MUST 经 store 原语改图、再经 `self._mcs.run_compaction(changed)` 过守门
- **AND** `merge` 工具的 `readonly` MUST 为 `False`（不进只读召回白名单）

### Requirement: MemoryStore 结构化 ingest 原语

`MemoryStore` SHALL 提供 `ingest_structured(content: str, timestamp: str, work_id: str | None = None) -> str`：在单 worker 线程（`_submit`）内执行 `wctx = self._mcs.ingest(IngestInput(content=content, timestamp=timestamp, work_id=work_id))`，返回 `wctx.event_node.id`。该原语用于整合管线把精炼条目逐条入图，事件时间忠实落 `event_meta.timestamp`；`work_id` 非空时归该作品 universe、触发 ③b。调用方线程 MUST NOT 直接触碰 MCS。

> 偏离历史：旧 `personal-memory-system` 设计靠子类化 `MemStore(MemoryStore)` 规避改 `mcs_agent`；现架构"走 agent"，直接在 `MemoryStore` 上新增此原语，无需子类。原有 `learn(text, work_id=None)`（只收 str、时间盖 now）保留。

#### Scenario: 结构化 ingest 落事件时间

- **WHEN** 调用 `ingest_structured("今天和团队讨论了新方案", "2026-06-27T14:30:00")`
- **THEN** MUST 在 worker 线程内 `mcs.ingest(IngestInput(content=..., timestamp="2026-06-27T14:30:00"))`
- **AND** 返回的事件节点 `event_meta.timestamp` MUST 为 `2026-06-27T14:30:00`（非调用时刻）
- **AND** MUST 返回该事件节点 id

#### Scenario: 结构化 ingest 透传 work_id

- **WHEN** 调用 `ingest_structured(content, timestamp, work_id="三国演义")`
- **THEN** MUST 在 worker 线程内 `mcs.ingest(IngestInput(content=..., timestamp=..., work_id="三国演义"))`
- **AND** `ctx.target_universe` MUST 经 universe 注册表规范化为 `"三国演义"`、阶段 ③b MUST 被触发

#### Scenario: 经单 worker 线程

- **WHEN** 调用 `ingest_structured`
- **THEN** MUST 经 `_submit` 排入单 worker 线程执行（调用方线程 MUST NOT 直接触碰 MCS）

### Requirement: 回答侧语言跟随（主动对齐）

`MemoryAgent` 的 system prompt MUST 包含语言跟随规则，要求 LLM：① 用**用户消息的语言**回答（英文问全程英文答、中文问中文答）；② 当记忆图节点内容与用户语言不一致时，引用其信息 MUST **转成用户语言转述**、不原文照搬；③ 不确定用户语言时 MUST **先据用户消息判断再作答**（主动对齐，而非被动转述）。该规则 MUST 追加在**任意** `system_prompt`（含调用方自定义的 `system_prompt`）之后，使 bench 覆盖 prompt 等自定义场景同样吃到。此要求由 `mcs_agent/loop.py` 的 `LANGUAGE_FOLLOW_PROMPT`（在 `_build_system` 中无条件追加）实现。

#### Scenario: 英文问英文答

- **WHEN** 用户以英文消息提问
- **THEN** agent 最终回复 MUST 为英文

#### Scenario: 中文问中文答

- **WHEN** 用户以中文消息提问
- **THEN** agent 最终回复 MUST 为中文

#### Scenario: 节点语言与用户语言不一致时转述

- **WHEN** 记忆图节点内容为中文，但用户以英文提问
- **THEN** 回复在引用该节点信息时 MUST 转成英文转述
- **AND** MUST NOT 原文照搬中文节点内容

#### Scenario: 语言跟随规则追加在自定义 prompt 之后

- **WHEN** 调用方传入自定义 `system_prompt` 构造 `MemoryAgent`
- **THEN** 语言跟随规则 MUST 仍被追加在该自定义 prompt 之后
- **AND** 自定义角色文本 MUST 出现在语言跟随规则之前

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

