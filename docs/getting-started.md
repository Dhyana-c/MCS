# 上手指南

[文档索引](INDEX.md) · [核心理念](concepts.md) · [图模型与建图](graph.md) · [多跳检索](retrieval.md) · [迁移与兼容边界](migration.md)

从零跑通 MCS 原生 `Graph`：安装 → 离线演示 → 写入与建图 → 检索与回答 → 维护 → 迁移旧库 / 启动服务。

## 1. 安装

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux
pip install -e ".[dev]"
```

可选依赖按需安装：`.[vector]`（`numpy`，本地向量索引）、`.[claude]`（Anthropic SDK）、`.[yaml]`（PyYAML）、`.[mcp]`（MCP SDK + PyYAML）、`.[agent]`（FastAPI + Uvicorn + Pydantic）。

向量检索是**可选项**：核心包与所有默认命令都不依赖 `numpy` 或任何向量服务，未开启时检索走关键词（BM25）。只有显式加 `--vectors` / `--embedding` 或设置 `MCS_EMBEDDING` 才会启用向量。

## 2. 离线演示（无需 API key）

```powershell
# 内存库演示压缩前后的一跳变化、有向路径与事件时间线
.venv\Scripts\python.exe -m mcs demo

# 可选：需先安装 .[vector] 并启动本机 BGE-M3 服务（http://127.0.0.1:11345/v1/embeddings）
.venv\Scripts\python.exe -m mcs demo --vectors

# 无密钥跑通 Python 示例（mock 确定性抽取）
$env:MCS_LLM_MODE='mock'
.venv\Scripts\python.exe examples/basic_usage.py
.venv\Scripts\python.exe examples/wiki_example.py
```

## 3. 创建原生图并写入

`Graph` 直接同步提交到 SQLite（`APP_ID = 0x4D435332`），无需手动 `save`。如果使用真实模型，`RequestBudget` 默认 `strict=True`（要求传入可信 `counter`）；本地试验请显式传 `RequestBudget(strict=False)`（UTF-8 字节估算）。

### 方式 A：CLI 写入与查询

CLI 默认自动读取当前目录的 `.env`（可设 `MCS_NO_DOTENV=1` 禁用），也可直接在当前进程中设置 `MCS_MODEL`、`MCS_API_KEY`（及可选 `MCS_BASE_URL`）。

```powershell
# 单文件写入（可选 --version 保存文档新版本）
.venv\Scripts\python.exe -m mcs ingest example.txt --db memory.db --version v1 --allow-estimate

# 批量目录导入（支持断点续跑与并发抽取/消歧）；默认只用关键词检索，不需要向量服务
.venv\Scripts\python.exe -m mcs ingest ./articles --db memory.db --checkpoint ./jobs/import --workers 6 --resolve-workers 3 --allow-estimate

# 补修缺失端点的 pending 事实
.venv\Scripts\python.exe -m mcs supplement --repair-pending --db memory.db --checkpoint ./jobs/repair --workers 6 --allow-estimate

# 发起多跳查询（可选 --trace-db 记录执行回放）
.venv\Scripts\python.exe -m mcs_agent query "李四的正式编制在哪里？" --db memory.db --trace-db trace.db --allow-estimate

# 可选：开启向量。--vectors 走本机 BGE-M3 服务（先装 .[vector]），--embedding local 走进程内模型（先装 .[local]）
# 服务不可用时写入照常提交，检索自动回退关键词，只打一行告警
.venv\Scripts\python.exe -m mcs ingest ./articles --db memory.db --checkpoint ./jobs/import --workers 6 --resolve-workers 3 --vectors --allow-estimate
```

### 方式 B：Python（`create_agent` + `Graph`）

```python
from mcs import Graph, RequestBudget
from mcs_agent import create_agent

budget = RequestBudget(strict=False)  # 生产环境请传入 counter=...

# 推荐：通过 create_agent 获取带证据的问答能力（原生参数下默认 allow_learn=False）
agent = create_agent(
    "memory.db",
    provider="deepseek",
    model="deepseek-chat",
    api_key="sk-...",
    budget=budget,
    evidence_guidance=True,
)
try:
    print(agent.chat("A 的正式编制在哪个部门？请核对借调记录。"))
finally:
    agent.memory.shutdown()

# 只读检查图状态、检索与原文证据（不需要 LLM key）
graph = Graph("memory.db")
try:
    print(graph.graph_summary())
    print(graph.search("深度学习", mode="keyword"))
    print(graph.read_source("<节点ID>", scope="context"))
finally:
    graph.shutdown()
```

### 方式 C：兼容门面（`create_mcs` / `Phase1Builder`）

旧调用名仍然可用，但底层只构建原生 `Graph`，不再支持自定义插件。

```python
from mcs import RequestBudget, create_mcs

mcs = create_mcs(
    llm="deepseek",
    db_path="memory.db",
    plugin_configs={"deepseek_llm": {"api_key": "sk-..."}},
    budget=RequestBudget(strict=False),
)
ctx = mcs.ingest("深度学习是机器学习的一个子领域，使用多层神经网络来学习数据的表示。")
print(ctx.native_result.source_id, ctx.native_result.fact_ids)
mcs.shutdown()
```

## 4. 维护与排查

```powershell
# 只读查看超预算中心（不调用 LLM）
.venv\Scripts\python.exe -m mcs plan --db memory.db

# 显式授权执行压缩维护（会调用 LLM）
.venv\Scripts\python.exe -m mcs maintain --db memory.db --limit 2 --allow-estimate

# 重建向量索引（仅访问本地向量服务）
.venv\Scripts\python.exe -m mcs reindex --db memory.db

# 查来源、修订历史与查询回放
.venv\Scripts\python.exe -m mcs source <节点ID> --db memory.db
.venv\Scripts\python.exe -m mcs history <节点ID> --db memory.db --html history.html
.venv\Scripts\python.exe -m mcs replay <run_id> --trace-db trace.db --html replay.html
```

## 5. 迁移旧库

如果手里有旧插件 SQLite 库，**不要直接用 `Graph` / `create_mcs` / `create_agent` 打开写入**，先做一次性只读重建迁移：

```powershell
.venv\Scripts\python.exe -m mcs migrate --allow-estimate --source old.db --target new.db --checkpoint ./jobs/migrate
```

详见[迁移与兼容边界](migration.md)。

## 6. 服务化部署

- **接入 Claude Code / Codex（无需 API key、无需向量服务）**：`pip install "mcs-core[mcp]"`，然后在项目目录运行 `mcs install-host --host claude`（或 `codex`），一条命令写好只读 MCP 工具、会话 hooks 与 Skill，见 [MCP Server](mcp-server.md)。
- **记忆 Agent HTTP 服务 + 前端 UI**：见[记忆 Agent](memory-agent.md)（`mcs-agent` / `python -m mcs_agent`）。
- **MCP stdio Server**：见[MCP Server](mcp-server.md)（`mcs-mcp` / `python -m mcs_mcp`）。
- 两者当前默认的严格 `RequestBudget` 行为见[已知问题](known-issues.md)。

## 下一步

- [核心理念](concepts.md) — 上下文作为工作记忆、可逆遗忘与能力边界
- [架构总览](architecture.md) — 单一 `Graph` 内核、存储与目录结构
- [API 参考](api-reference.md) — 完整公开签名速查
- [配置说明](configuration.md) — YAML 与环境变量
- [评测与能力边界](evaluation.md) — 复测方法与实测数据
