## ADDED Requirements

### Requirement: LLM 调用追踪数据结构

`mcs_agent/trace.py` SHALL 定义三个 dataclass：

- `LLMCallTrace`：记录单次 LLM 调用。字段：`model: str`、`latency_ms: float`、`token_usage: TokenUsage | None`（含 `prompt_tokens` / `completion_tokens` / `total_tokens`）、`timestamp: float`（`time.time` 墙钟时间）、`request_summary: list[MessageSummary]`（每条消息 `role` + `content[:100]`）、`response_summary: str`（`content[:200]`）、`tool_call_names: list[str]`（LLM 请求的工具名列表）
- `ToolCallTrace`：记录单次工具调用。字段：`tool_name: str`、`args_summary: str`（参数 JSON 的 `[:200]`）、`result_summary: str`（返回文本 `[:200]`）、`latency_ms: float`、`error: str | None`（异常信息，无异常时为 None）
- `ChatTrace`：记录一次完整 chat 链路。字段：`user_message: str`（用户输入 `[:100]`）、`reply: str`（最终答复 `[:200]`）、`llm_calls: list[LLMCallTrace]`、`tool_calls: list[ToolCallTrace]`、`total_latency_ms: float`、`total_tokens: int | None`（所有 LLM 调用的 token 总和，任一缺失时为 None）

#### Scenario: 数据结构完整性

- **WHEN** 构造 `ChatTrace`
- **THEN** MUST 包含该次 chat 的所有 LLM 调用和工具调用记录
- **AND** `total_latency_ms` MUST 为从 `chat()` 入口到返回的墙钟时间
- **AND** `total_tokens` MUST 为所有 `LLMCallTrace.token_usage.total_tokens` 之和（任一为 None 时整体为 None）

#### Scenario: 摘要截断

- **WHEN** LLM 响应 content 或工具返回文本超过摘要上限
- **THEN** MUST 截断至上限长度（`response_summary[:200]`、`result_summary[:200]`），MUST NOT 存完整内容

---

### Requirement: llm_call 内部提取 token 用量和延迟

`OpenAIAgentLLM.chat()` / `AnthropicAgentLLM.chat()` SHALL 从 SDK 响应提取 usage 与 latency，构造 `LLMCallTrace` 并赋给 `AssistantMessage.trace` 一等字段（`make_openai_llm_call` 仅为废弃别名，内部委托 `OpenAIAgentLLM` 并回填 `_trace` 键以保旧 dict 口径）。

#### Scenario: 提取 token usage

- **WHEN** OpenAI SDK 响应含 `usage` 字段（非 None）
- **THEN** `AssistantMessage.trace`（废弃别名 `make_openai_llm_call` 经 CallableAgentLLM 回填到 dict `_trace` 键）MUST 包含 `LLMCallTrace`，其中 `token_usage` 为实际值

#### Scenario: usage 字段缺失

- **WHEN** OpenAI SDK 响应的 `usage` 为 None 或不存在
- **THEN** `LLMCallTrace.token_usage` MUST 为 None，MUST NOT 崩溃

#### Scenario: 延迟记录

- **WHEN** `llm_call` 执行
- **THEN** `OpenAIAgentLLM.chat()` / `AnthropicAgentLLM.chat()` SHALL 用 `time.perf_counter` 记录调用开始到响应返回的毫秒数，填入 `LLMCallTrace.latency_ms`（废弃别名 `make_openai_llm_call` 经委托同样满足）

#### Scenario: mock llm_call 无 trace

- **WHEN** 注入的 mock `llm_call` 返回的 dict 不含 `_trace` 键
- **THEN** `CallableAgentLLM` 将 `AssistantMessage.trace` 置为 None，`loop.py` 跳过该次 LLM 调用的 trace 追加（不构造默认 `LLMCallTrace`），MUST NOT 崩溃

---

### Requirement: _trace 键剥离

`loop.py` SHALL 从 `AssistantMessage.trace` 提取 `LLMCallTrace` 到 `llm_traces`，随后构造追加到 `messages` 的 assistant dict 仅含 `role`/`content`/`tool_calls`（`AssistantMessage` 已将 trace 与消息载荷分离，无需剥离）。经废弃别名 `make_openai_llm_call` 注入的 dict 由 `CallableAgentLLM` 先把 `_trace` 键提到 `AssistantMessage.trace`、再丢弃 dict（dict 不进入 messages）。

#### Scenario: 追加前剥离

- **WHEN** `llm_call` 返回的 `AssistantMessage` 含 `trace` 字段（为 `LLMCallTrace` 实例）
- **THEN** 追加到 `messages` 的 assistant dict MUST NOT 含 `_trace` 键（仅 `role`/`content`/`tool_calls`）
- **AND** `AssistantMessage.trace` 中的 `LLMCallTrace` MUST 被提取到 `ChatTrace.llm_calls`

#### Scenario: 无 _trace 键时不崩溃

- **WHEN** 返回的 dict 不含 `_trace` 键（如 mock）
- **THEN** MUST 跳过 trace 提取，正常执行

---

### Requirement: MemoryAgent.chat 构造 ChatTrace 并回调

`MemoryAgent.chat()` SHALL 构造 `ChatTrace` 聚合该次对话的所有 LLM 调用和工具调用记录，并在 `chat()` 返回前调用 `on_trace(chat_trace)` 回调（如果非 None）。

#### Scenario: 完整 chat 追踪

- **WHEN** 一次 `chat()` 执行了 N 次 LLM 调用和 M 次工具调用
- **THEN** 构造的 `ChatTrace` MUST 含 N 条 `llm_calls` 和 M 条 `tool_calls`
- **AND** `total_latency_ms` MUST 为整个 `chat()` 的墙钟耗时

#### Scenario: 回调异常隔离

- **WHEN** `on_trace` 回调抛出异常
- **THEN** 异常 MUST 被隔离为 `logger.warning`，MUST NOT 影响 `chat()` 的正常返回值

#### Scenario: 无回调时静默

- **WHEN** `MemoryAgent` 未设置 `on_trace`（默认 None）
- **THEN** `chat()` MUST 正常工作，MUST NOT 产生任何副作用

---

### Requirement: 工具调用追踪

`MemoryAgent._dispatch()` SHALL 记录每次工具调用的 `ToolCallTrace`，包括工具名、参数摘要、返回摘要、延迟、异常信息。

#### Scenario: 正常工具调用

- **WHEN** 工具调用正常返回
- **THEN** `ToolCallTrace.error` MUST 为 None
- **AND** `ToolCallTrace.result_summary` MUST 为返回文本的 `[:200]`

#### Scenario: 工具调用异常

- **WHEN** 工具调用抛出异常
- **THEN** `ToolCallTrace.error` MUST 为 `"{类型}: {信息}"` 格式
- **AND** `ToolCallTrace.result_summary` MUST 为 `"[error] ..."` 格式（与当前错误文本一致）

#### Scenario: 非法 JSON 参数

- **WHEN** 工具调用的 `arguments` 不是合法 JSON
- **THEN** `ToolCallTrace.error` MUST 记录此情况
- **AND** 异常隔离行为 MUST 不变（返回 `[error]` 文本，不中断 loop）

---

### Requirement: 结构化日志输出 ChatTrace

`build_agent_from_env()` SHALL 为 `MemoryAgent` 配置 `on_trace` 回调，使用 `logging.info` + `json.dumps` 输出脱敏的结构化聚合指标（调用数、工具名、总延迟、总 token、消息长度），不含用户原文摘要，日志为 JSON 可解析。

#### Scenario: trace 日志输出

- **WHEN** 一次 `chat()` 完成
- **THEN** MUST 通过 `logging.info` 输出脱敏的结构化聚合指标（不含用户原文摘要），日志为 JSON 可解析

#### Scenario: 不影响响应

- **WHEN** trace 日志输出耗时或失败
- **THEN** MUST NOT 影响 `/chat` API 的响应时间和正确性

## MODIFIED Requirements

### Requirement: LLM 调用可注入

`MemoryAgent` SHALL 接受 `AgentLLMInterface` 后端或裸 `llm_call(messages, tools) -> dict` callable（经 `CallableAgentLLM` 自动适配）。生产后端（`OpenAIAgentLLM`/`AnthropicAgentLLM`）返回 `AssistantMessage`，trace 为一等字段；废弃别名 `make_openai_llm_call` 仍返回 dict 并回填 `_trace` 键（经 `CallableAgentLLM` 提取为 `AssistantMessage.trace`）。追加到 `messages` 的 assistant dict 不含 trace 数据。

#### Scenario: 测试注入 mock

- **WHEN** 测试构造 `MemoryAgent(memory, scripted_llm_call)`
- **THEN** loop MUST 使用注入的 callable，不依赖真实 LLM API
- **AND** mock 返回的 dict 不含 `_trace` 键时 MUST 正常工作

#### Scenario: 生产 llm_call 含 _trace

- **WHEN** 生产后端返回 `AssistantMessage`（trace 为一等字段）或废弃别名 `make_openai_llm_call` 返回的 dict 含 `_trace` 键
- **THEN** `MemoryAgent` MUST 提取 trace 数据（`AssistantMessage.trace` 或经 `CallableAgentLLM` 从 dict `_trace` 键提取）
- **AND** 追加到 `messages` 的 assistant dict MUST NOT 含 trace 数据
