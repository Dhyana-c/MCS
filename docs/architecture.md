# MCS 架构总览

[文档索引](INDEX.md) · [核心理念](concepts.md) · [图模型](graph.md) · [多跳检索](retrieval.md) · [迁移与兼容边界](migration.md)

先读[设计手册](system-design.md)了解端到端过程，再用本页定位包、代码和数据表。当前内核为**单一原生 `Graph`**。旧插件架构已整体移除，历史规范归档于 `openspec/archive/legacy-specs/`。

## 1. 系统全景

系统由 `mcs-core` 发行物中的三个顶层包组成：`mcs`（图内核与 CLI）、`mcs_agent`（ReAct 记忆 Agent、HTTP API 与前端 UI）、`mcs_mcp`（MCP stdio 薄适配层）。这些入口复用同一份 `Graph` 实现，实例和 SQLite 文件由调用方选择。

```mermaid
flowchart TB
    subgraph ENTRY["入口层"]
        PY["Python 直接调用"]
        CLI["python -m mcs"]
        WEB["mcs_agent.app (FastAPI + UI)"]
        MCP["mcs_mcp.server (MCP stdio)"]
        BENCH["bench / examples"]
    end

    subgraph AGENT["Agent 层 · mcs_agent/"]
        AB["AgentBuilder / create_agent"]
        MA["MemoryAgent (loop.py)"]
        FC["focus.py / attention.py / context.py"]
        GT["graph_tools.py / tools.py"]
        LLM["llms/ (OpenAI / Anthropic / Callable)"]
    end

    subgraph FACADE["兼容门面 · mcs/"]
        CM["create_mcs / Phase1Builder / MCSBuilder"]
        MCS["MCS (mcs/core/mcs.py)"]
    end

    subgraph CORE["单一原生内核 · mcs/core/ + mcs/stores/"]
        G["Graph (graph.py)"]
        W["Writer / bulk / supplement"]
        I["Index / Embedding (index.py)"]
        P["provenance / revisions / audit / ranking"]
        B["RequestBudget (request_budget.py)"]
        S["Store (graph_store.py, SQLite)"]
    end

    PY --> SDK["Memory.from_env"]
    SDK --> AB
    PY --> G
    PY --> AB
    PY --> CM
    CLI --> G
    CLI --> AB
    WEB --> AB
    MCP --> AB
    MCP --> HOST["HostSessionManager"]
    HOST --> GT
    BENCH --> G
    BENCH --> CM

    AB --> MA
    MA --> FC
    MA --> GT
    MA --> LLM
    GT --> G

    CM --> MCS
    MCS --> G

    G --> W
    G --> I
    G --> P
    G --> B
    G --> S
```

> **严格单向依赖**：`mcs_mcp → mcs_agent → mcs`。`mcs/` 不依赖 `mcs_agent`、`mcs_mcp` 或 `bench`；共享的模型适配器、轻量调用追踪模型、`DEFAULT_BASE_URLS` 和 `bounded_chat` 均位于 `mcs/core/llms/`（`mcs_agent/llms/` 与 `mcs_agent/trace.py` 仅保留兼容再导出）。边界由 `tests/test_public_facade.py::test_package_dependency_boundaries_are_clean` 自动守门。

## 2. 目录结构

```text
mcs/
├── __init__.py          # 公开门面导出（零 mcs_agent 依赖）
├── __main__.py          # CLI：demo / ingest / plan / maintain / reindex / supplement /
│                        #      history / undo / review / source / replay / migrate
├── rendering.py         # 渲染辅助（如 ingest 状态摘要）
├── core/
│   ├── graph.py         # Graph：统一读写、查询、证据、维护公共 API
│   ├── llms/            # 共享 LLM 适配器、build_llm、bounded_chat、DEFAULT_BASE_URLS 与追踪模型
│   ├── ingest.py        # Writer：抽取、消歧、校验、原子写入与结构化事件
│   ├── bulk.py          # ingest_documents：并发抽取、波次预判消歧、断点续跑与批量索引
│   ├── supplement.py    # repair_pending：缺失端点事实的批量补修
│   ├── index.py         # Embedding / Index：自身向量、一跳向量、混合检索与邻域重排
│   ├── provenance.py    # originals / evidence / endorsements / 坐标校验与多粒度渲染
│   ├── revisions.py     # Revisions：证据驱动的 correct / merge / split、独立复核与 undo
│   ├── ranking.py       # 文档级排名、来源提示与原文 BM25 重排
│   ├── request_budget.py # RequestBudget / Ledger / guard() / settle()
│   ├── audit.py         # 可选执行追踪数据库录制与 replay
│   ├── inspection.py    # 只读 HTML 导出（replay timeline / revision lineage）
│   ├── migrate.py       # 旧插件库只读重建迁移
│   ├── contracts.py     # WriteContext / CommitResult 兼容结果对象
│   ├── builder.py       # MCSBuilder：将 MCSConfig 校验并映射到单一 Graph
│   ├── mcs.py           # MCS 兼容门面（委托 Graph，移除旧插件方法）
│   ├── checkpoint.py    # 导入任务等断点 JSON 原子读写
│   ├── summaries.py     # 热点组和阶段摘要
│   ├── rules.py         # 可信用户规则的生成、更新和匹配
│   ├── catalog.py / frames.py / adapters.py  # 原文阅读顺序、上下文和结构适配
│   ├── capacity.py / activation.py           # 一跳分组、引用热度
│   ├── resolution.py / step_ingest.py        # 消歧分页和宿主分步写入
│   ├── calibrated_estimator.py # Agent 上下文估算器
│   └── errors.py        # MemoryShuttingDown 等错误类型
├── stores/
│   └── graph_store.py   # 原生 SQLite Store（APP_ID=0x4D435332）、schema 与触发器
├── entities/
│   ├── config.py        # MCSConfig / from_file YAML 解析（保留兼容字段）
│   ├── decisions.py     # IngestInput / SourceData 等输入数据结构
│   └── graph.py         # 历史实体常量兼容
├── presets/
│   └── phase1.py        # create_mcs / Phase1Builder / NativeCapability
├── diagnostics/
│   └── graph_quality.py # 原生库结构与证据覆盖诊断
└── utils/               # env_expand / imports / text_utils / timestamps / tokenizer

mcs_agent/
├── __init__.py          # 公开导出
├── __main__.py          # python -m mcs_agent（无参数起 Web 服务；query/evaluate 跑 Agent CLI）
├── builder.py           # LLMConfig / AgentConfig / AgentBuilder / create_agent
├── memory.py            # 脚本 SDK，统一导入和查询
├── host_session.py      # 宿主任务和工具档案
├── answerer.py / codec.py # 末轮交付、ID 与来源头压缩
├── loop.py              # MemoryAgent 主循环
├── focus.py             # 查询期证据档案、焦点切换与受控装窗
├── attention.py         # 摘录、词项与引用辅助
├── context.py           # SessionContext 存根折叠与上下文预算
├── graph_tools.py       # 将工具集适配为原生 Graph 方法（含 events_for / revise）
├── tools.py             # BUILTIN_TOOLS 注册表与 ToolsetConfig
├── trace.py             # ChatTrace / LLMCallTrace / ToolCallTrace
├── app.py               # FastAPI 基础路由（/health /chat /graph/expand）与 static UI
├── llms/                # 兼容再导出自 mcs.core.llms
└── static/index.html    # 对话前端

mcs_mcp/
├── __init__.py / __main__.py
└── server.py            # MCPServer + FastMCP stdio 服务（query / ingest）
```

## 3. 原生 SQLite 存储分层

[`graph_store.py`](../mcs/stores/graph_store.py) 用 `PRAGMA application_id = 0x4D435332` 标识原生图库（与旧插件库通过 `storage_layout()` 区分）。核心表按职责分组：

| 分组 | 核心表 | 关键约束 / 触发器 |
|---|---|---|
| 知识图与方向 | `nodes`（`entity`/`fact`）、`aliases`、`fact_entities`、`adjacency` | `valid_incidence` 保证事实只连实体且同 `universe`；`valid_arc` 保证可见边必须源于 `fact_entities` |
| 事件层 | `events`、`event_refs`（及 `active_events` 视图） | `immutable_event` 禁止原地 `UPDATE`；独立于压缩，按时间索引 `chronological` |
| 来源与修订 | `documents`、`originals`、`source_locations`、`evidence`、`endorsements`、`pending`、`redirects` | 原文哈希与版本不可变；修订经独立复核与事务校验，保留历史重定向 |
| 维护与索引 | `cuts`、`dependencies`、`vector_jobs`、`vectors` | 节点/边增删改经触发器自动把受影响中心写入 `vector_jobs`，停用过期一跳向量 |

其他常用表见[记忆层与刷新策略](memory-layers.md)。其中 `neighborhood_pages` 记录完整邻居分组，`memory_activation` 记录引用热度，`source_docs`、`source_segments` 和 `chunk_frames` 支持原文导航，`summaries` 和 `summary_members` 保存派生内容和组成员。

## 4. 关键运行链路

1. **写入链路**：`Graph.ingest` / `ingest_document` / `ingest_documents` → 登记原文哈希与分块 → `Writer` 抽取并逐字校验 `quote` / `time` / `refs` → 候选召回（名称/别名/自身向量）+ 模型消歧 → 按来源块在事务中提交实体、事实、事件、证据与 `pending` → 按配置刷新向量。详细规则见[图模型与建图](graph.md)。
2. **检索链路**：`agent.chat` → `focus.py` 维护查询档案与未决焦点 → 调用 `search` / `associate` / `reason` / `timeline` / `events_for` / `recall` / `read_source` → `RequestBudget` 在 SDK 边界校验完整负载 → 按需复核与引用校验 → 输出回答与可选 `ChatTrace`。详细流程见[多跳检索与上下文管理](retrieval.md)。
3. **维护链路**：`pressure` 识别超预算中心 → `propose` 搜索替代路径 → `compact` 由模型审核语义等价性 → 事务内检查可达性与依赖后写入 `cuts`/`dependencies`。付费维护默认不自动开启（需显式 `maintain(apply=True)` 或 `auto_split=True`）。
4. **线程模型**：原生 `Graph` 通过可重入锁 `RLock` 串行化写入/状态变更，不再依赖旧 `MemoryStore` 的单 worker 线程池；`mcs_mcp` 仅在外层用 `asyncio.to_thread` 避免阻塞 stdio 事件循环。

## 5. 兼容门面与迁移边界

- `create_mcs`、`Phase1Builder`、`MCSBuilder`、`MCS` 保留既有工厂和调用名，但**不再支持自定义插件加载、独立读写模型或 `prompt_overrides`**，遇到无法映射的配置直接抛 `NotImplementedError` 或 `ValueError`。
- `create_agent` 同时支持原生参数（`model` / `provider` / `api_key` / `budget`）和旧 `llm_*` / `mcs_config` 参数，但底层统一构建 `Graph`。
- 旧插件库的转换边界、已删除 API 与一次性重建流程见[迁移与兼容边界](migration.md)。
