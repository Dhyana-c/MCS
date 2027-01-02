# 记忆 Agent 与 Web 服务

[文档索引](INDEX.md) · [多跳检索与上下文管理](retrieval.md) · [API 参考](api-reference.md) · [MCP Server](mcp-server.md)

`mcs_agent` 是建在原生 `Graph` 之上的 ReAct 记忆助手，包含查询循环、证据焦点管理、可配置工具集、可插拔 LLM 适配器以及基础 FastAPI 服务和前端对话界面。

> 个人记忆应用（碎片 / 整合 / 日记 / 召回 / 管理看板）已拆为独立产品 **`mcs-mem`**（单向依赖 `mcs_mem` → `mcs_agent` → `mcs`），详见 https://github.com/Dhyana-c/mcs-mem。

## 1. 核心组件

| 模块 | 职责 |
|---|---|
| [`loop.py`](../mcs_agent/loop.py) | `MemoryAgent` 主循环、工具分发、追踪发布与默认系统提示词 |
| [`focus.py`](../mcs_agent/focus.py) | 查询期证据档案、`focus_id` / `pending` / `conclude` / `restore` 与受控装窗 |
| [`attention.py`](../mcs_agent/attention.py) | 摘录、词项覆盖与引用编号解析 |
| [`context.py`](../mcs_agent/context.py) | `SessionContext` 存根折叠与会话级预算兜底（`context_budget` 开启时启用） |
| [`graph_tools.py`](../mcs_agent/graph_tools.py) | 原生 `Graph` 唯一共享工具表（`build_native_tools`）、严格 schema 白名单校验与提示词 |
| [`host_session.py`](../mcs_agent/host_session.py) | 无模型、按 `task_id` 隔离的任务执行层（供 `mcs-mcp --host-native` 复用，Preview） |
| [`tools.py`](../mcs_agent/tools.py) | `BUILTIN_TOOLS` 注册表与 `ToolsetConfig` |
| [`builder.py`](../mcs_agent/builder.py) | `LLMConfig` / `AgentConfig` / `AgentBuilder` / `create_agent` |
| [`llms/`](../mcs_agent/llms/) | `OpenAIAgentLLM`、`AnthropicAgentLLM`、`CallableAgentLLM` |
| [`trace.py`](../mcs_agent/trace.py) | `ChatTrace`、`LLMCallTrace`、`ToolCallTrace`、`ContextEvent` |
| `app.py` | FastAPI 基础路由（`/health`、`/chat` 结构化错误映射、`/graph/expand`、`/trace/latest?run_id=`）与 `static/index.html` |

> 旧 `MemoryStore`（单 worker 线程池包装）已移除；原生 `Graph` 通过可重入锁 `RLock` 串行化写入，并维护 Store 关闭状态。

## 2. 实际暴露的原生工具

虽然 `tools.py` 保留了历史 `BUILTIN_TOOLS` 注册表项，但 `AgentBuilder.build()` 和 `configure_graph_tools()` 会通过 `build_native_tools()` 暴露统一的原生 `Graph` 工具集（严格按 schema 白名单校验，隐藏并拒绝未实现多空间的 `universe`/`work_id`）：

| 工具 | 默认启用 | 说明 |
|---|---|---|
| `search` | 是 | `keyword` / `vector` / `hybrid`；支持 `kind`（`all`/`entity`/`fact`/`event`/`chunk`）、分页 |
| `associate` | 是 | 用 `seed_id` 展开单个中心或 G 组，`query` 可重排热点组，`complete=true` 核查原始参与关系。超大结果可按完整记录分组 |
| `reason` | 是 | 按可见出边搜索有向路径（`find_path`） |
| `events_for` | 是 | 按实体随机抽样完整事件原文（单次不重复） |
| `timeline` | 是 | 按时间半开区间和实体筛选事件 |
| `recall` | 是 | 查看来源块、文档目录或段落预览，支持 `view=chunks/catalog/segments` |
| `read_source` | 是 | 回溯证据；支持 `scope`（`quote`/`context`/`paragraph`/`chunk`/`document`/`lineage`）、`before`/`after`/`start` |
| `restore` | 查询档案提供 | 用本次查询的 `ref` 恢复已读档案，`offset` 继续读字符或 `group` 切换完整分组 |
| `learn` | 取决于 `allow_learn` | 原生 `create_agent` 默认 `False`；旧 `llm_*` 参数及 `AgentConfig` 默认 `True` |
| `revise` | 取决于 `auto_revise` | 默认 `False`（自动触发仍属**实验性质**）；仅在 `auto_revise=True` 时暴露并允许基于本轮 `read_source` 证据提出修正建议 |

> 旧工具 `split`、`merge`、`get_cross_universe_edges`、`link_cross_universe` 已从注册表移除；`generalize` 当前未加入 `AgentBuilder` 默认启用列表（如需使用可直接在 Python 调用 `graph.generalize(node_ids, focus=...)`）。

## 3. 查询与上下文管理

- 焦点切换、证据档案、`restore`、可选 `evidence_guidance=True`（多跳回读提示）、`RequestBudget` 装窗公式和 `ChatTrace` 字段详解见[多跳检索与上下文管理](retrieval.md)。
- 启用 `trace_path` 或 `auto_revise=True` 后的回放与修订规则见[原文溯源与修正](provenance.md)。
- 默认语言跟随规则要求使用用户消息语言回答，并在引用不同语言节点时转述。

## 4. Python 构造方式

```python
from mcs import RequestBudget
from mcs_agent import create_agent

agent = create_agent(
    "memory.db",
    provider="deepseek",
    model="deepseek-chat",
    api_key="sk-...",
    budget=RequestBudget(strict=False),  # 生产环境建议传 counter=...
    allow_learn=False,
    auto_revise=False,
    evidence_guidance=True,
)
try:
    reply = agent.chat("帮我查一下相关事实并注明原文依据")
finally:
    agent.memory.shutdown()
```

也可通过 `AgentConfig.from_file("agent.yaml")` 构造，见[配置说明](configuration.md#2-agentconfig-yamlagentyaml)。

## 5. FastAPI 服务与前端

> **说明**：Web UI 无认证，仅限本机 `127.0.0.1` 演示与调试，不面向公网或多用户部署。

安装可选依赖 `pip install -e ".[agent]"`（及 `.[yaml]`）：

```bash
export MCS_CONFIG=/path/to/mcs.yaml
export AGENT_LLM_API_KEY=sk-...
export AGENT_LLM_MODEL=deepseek-chat
export AGENT_LLM_PROVIDER=deepseek        # 默认 deepseek；可选 ollama / claude / openai
export MCS_ALLOW_ESTIMATE=1              # CLI 无自定义 counter 时显式启用 UTF-8 字节估算
# export AGENT_LLM_BASE_URL=...
mcs-agent                                # 或 python -m mcs_agent，默认 http://127.0.0.1:8000
```

`mcs-agent` 与 `python -m mcs_agent` 行为一致：不带参数启动服务，`query` / `evaluate` 走命令行，其他参数直接报错退出；需要 `--port` / `--db` / `--demo` 等选项时用 `mcs serve`。

基础路由：

| 路由 | 方法 | 作用 |
|---|---|---|
| `/health` | GET | 健康检查 `{"ok": true}` |
| `/chat` | POST `{message}` → `{reply}` | 运行一轮 `agent.chat()` |
| `/graph/expand` | GET `?node_id=__seed_root__` | 只读图可视化，转发 `agent.memory.graph_view(node_id)` |
| `/` | GET | 静态前端 `static/index.html` |

> **预算要求**：`build_agent_from_env()` 默认遵循严格预算；未设置 `MCS_ALLOW_ESTIMATE=1` 时会在启动阶段直接报错退出（避免页面加载正常但每次 `/chat` 返回 HTTP 500）。需要精确服务端 token 计数时，请编程式调用 `create_app(create_agent(..., budget=RequestBudget(counter=...)))`。`run()` 退出时会自动调用 `agent.memory.shutdown()`。

## 6. 与 MCP Server 的对比

| 维度 | `mcs_agent` | `mcs_mcp` |
|---|---|---|
| 决策方 | 自有 LLM（ReAct 循环） | 外部客户端（如 Claude Desktop） |
| 协议与入口 | HTTP（`/chat`）+ 前端 UI | MCP stdio（`query` / `ingest`） |
| 底层实例 | 直接持有 `MemoryAgent` + 原生 `Graph` | 内部构造 `MemoryAgent` + 原生 `Graph` |
| 工具粒度 | 7–9 个细粒度图原语 | 2 个粗粒度工具 |
