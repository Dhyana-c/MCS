# MCS - Maximum-Context Subgraph

MCS 将文本组织成带原文溯源的**实体、事实与事件**图，通过单一原生 `Graph` 内核统一存储、写入、检索、修订与维护。查询由 `mcs_agent` 的 ReAct 循环驱动：围绕当前焦点展开完整节点和可见一跳，按需回读并核验原文，在有限上下文窗口内交付带引用的回答。

> **架构已统一到单一 `Graph` 内核**：`create_mcs`、`Phase1Builder` 和 `MCS` 保留为兼容门面，但底层不再装配旧插件管线、旧存储或第二套查询引擎。已有旧插件 SQLite 库必须先运行只读重建迁移命令 `python -m mcs migrate --allow-estimate --source OLD.db --target NEW.db`，详见 [迁移与兼容边界](docs/migration.md)。

## 快速开始

### 安装

PyPI 发行物为 **`mcs-core`**（包含图引擎 `mcs`、记忆 Agent `mcs_agent` 和 MCP 服务 `mcs_mcp`）：

```bash
pip install mcs-core            # 从 PyPI 安装
# 本地开发：
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux
pip install -e ".[dev]"
```

可选依赖按需安装：`.[vector]`（`numpy`，本地向量检索）、`.[claude]`（Anthropic SDK）、`.[yaml]`（PyYAML）、`.[mcp]`（MCP SDK + PyYAML）、`.[agent]`（FastAPI + Uvicorn + Pydantic）。

> 个人记忆应用（碎片 / 整合 / 日记 / 召回 / 管理看板）是独立产品 **`mcs-mem`**（依赖 `mcs-core`）：`pip install mcs-mem`，详见 https://github.com/Dhyana-c/mcs-mem。

### 离线演示（无需 API key）

```bash
.venv\Scripts\python.exe -m mcs demo
# 如已安装 .[vector] 并启动本机 BGE-M3 服务（127.0.0.1:11345）：
.venv\Scripts\python.exe -m mcs demo --vectors
# 无密钥跑通示例脚本：
MCS_LLM_MODE=mock .venv\Scripts\python.exe examples/basic_usage.py
MCS_LLM_MODE=mock .venv\Scripts\python.exe examples/wiki_example.py
```

### Python 用法

**推荐：原生 `Graph` 与 `create_agent`**

`RequestBudget` 默认启用严格模式（要求传入可信的完整请求计数器 `counter`）。本地试验可显式传入 `RequestBudget(strict=False)`（UTF-8 字节估算，不保证服务端真实 token 数）。

```python
from mcs import Graph, RequestBudget
from mcs_agent import create_agent

# 1. 打开或创建原生图并带预算查询（默认 allow_learn=False，只读安全）
budget = RequestBudget(strict=False)
agent = create_agent(
    "memory.db",
    provider="deepseek",
    model="deepseek-chat",
    api_key="your-api-key",
    budget=budget,
    evidence_guidance=True,
)
try:
    print(agent.chat("A 的正式编制在哪个部门？请核对借调记录。"))
finally:
    agent.memory.shutdown()

# 2. 直接操作原生 Graph（搜索 / 展开 / 回读原文 / 维护）
graph = Graph("memory.db")
try:
    print(graph.search("深度学习", mode="hybrid"))
    print(graph.graph_summary())
finally:
    graph.shutdown()
```

**兼容门面：`create_mcs` / `Phase1Builder`**

```python
from mcs import RequestBudget, create_mcs

mcs = create_mcs(
    llm="deepseek",
    db_path="memory.db",
    plugin_configs={"deepseek_llm": {"api_key": "your-api-key"}},
    budget=RequestBudget(strict=False),
)
ctx = mcs.ingest("深度学习是机器学习的一个子领域，它使用多层神经网络来学习数据的表示。")
print(ctx.native_result.source_id, ctx.native_result.fact_ids)
print(mcs.search("深度学习", mode="keyword"))
mcs.shutdown()
```

`MCS.ingest` 返回兼容形状的 `WriteContext`，真实原生 ID 位于 `ctx.native_result`；旧运行时插件注册及 `write_pipeline` / `query_engine` 属性已移除，详见 [API 参考](docs/api-reference.md) 和 [迁移与兼容边界](docs/migration.md)。

### CLI 常用命令

配置环境变量 `MCS_MODEL`、`MCS_API_KEY`（及可选 `MCS_BASE_URL`）后可直接运行：

```bash
python -m mcs ingest ./articles --db memory.db --checkpoint ./jobs/import --workers 6 --resolve-workers 3 --vectors --allow-estimate
python -m mcs supplement --repair-pending --db memory.db --checkpoint ./jobs/repair --workers 6 --vectors --allow-estimate
python -m mcs_agent query "问题" --db memory.db --trace-db trace.db --allow-estimate
python -m mcs plan --db memory.db
python -m mcs maintain --db memory.db --limit 2 --allow-estimate
python -m mcs reindex --db memory.db
python -m mcs source <节点ID> --db memory.db
python -m mcs history <节点ID> --db memory.db --html history.html
python -m mcs replay <run_id> --trace-db trace.db --html replay.html
python -m mcs migrate --allow-estimate --source old.db --target new.db --checkpoint ./jobs/migrate
```

## 作为 Agent 服务与 MCP Server

- **Agent Web 服务（`mcs_agent`）**：提供 `/chat`、`/health`、`/graph/expand` 路由和基础前端对话 UI；CLI 启动需显式设置 `MCS_ALLOW_ESTIMATE=1`（见 [记忆 Agent](docs/memory-agent.md)）。
- **MCP stdio 服务（`mcs_mcp`）**：暴露 `query` 与 `ingest`（含可选 `work_id`），复用 `MCSConfig` YAML；CLI 启动需加 `--allow-estimate` 或设置 `MCS_ALLOW_ESTIMATE=1`（见 [MCP Server](docs/mcp-server.md)）。

## 文档导航

| 文档 | 说明 |
|------|------|
| [文档索引](docs/INDEX.md) | 全部现行与历史文档的统一入口 |
| [上手指南](docs/getting-started.md) | 安装、离线演示、建图、查询、维护与迁移 |
| [核心理念](docs/concepts.md) | 有限上下文、注意力转移、可逆遗忘与能力边界 |
| [架构总览](docs/architecture.md) | 单一 `Graph` 内核、模块结构、存储与兼容门面 |
| [图模型与建图](docs/graph.md) | 实体/事实/事件、可见方向压缩、批量导入与索引 |
| [多跳检索与上下文管理](docs/retrieval.md) | 焦点切换、原文回读、请求预算与检索追踪 |
| [原文溯源与修正](docs/provenance.md) | 文档版本、字符坐标、独立复核修正与执行回放 |
| [API 参考](docs/api-reference.md) | `Graph`、`Revisions`、`RequestBudget`、门面与 Agent API |
| [配置说明](docs/configuration.md) | `MCSConfig`、`AgentConfig`、YAML 与受支持字段 |
| [迁移与兼容边界](docs/migration.md) | 旧库只读重建、兼容/移除接口清单与校验 |
| [记忆 Agent](docs/memory-agent.md) / [MCP Server](docs/mcp-server.md) | 服务集成、工具清单与启动方式 |
| [评测与能力边界](docs/evaluation.md) | 指标口径、复测步骤与 MultiHop-RAG 实测结果 |
| [已知问题](docs/known-issues.md) / [常见问题](docs/faq.md) | 当前开放问题与常见疑问 |

## 评测摘要

最新 MultiHop-RAG 实验（609 篇全库、seed 42 抽 200 题、169 道有答案题、DeepSeek-V4.1-Flash-1017、关闭推理，**为引擎统一提交 `47c2169` 之前的实验记录，待复测**）：

- **原文重排 + 多跳回读**：Hit@10 **100%**，Recall@10 **91.62%**，前十找齐 **130/169（76.92%）**，引用文档找齐 **79/169（46.75%）**，标准证据句召回 **56.66%**。
- **历史重试记录 + 同口径原文重排**：前十找齐 **128/169**，引用文档找齐 **62/169**，标准证据句召回 **47.93%**。

完整对照、误差拆解与复现命令见 [评测与能力边界](docs/evaluation.md) 与 [focus609 报告](bench/multihop_rag/reports/focus609.md)。

## 贡献与许可证

欢迎贡献，请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。本项目基于 [MIT 许可证](LICENSE) 开源。
