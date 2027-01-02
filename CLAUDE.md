# MCS — Maximum-Context Subgraph

> AI 开发指引与项目宪法。下列约束针对**统一后的单一原生 `Graph` 内核**（提交 `47c2169` 起）；旧插件体系已移除，历史资料仅保留在 `docs/architecture.md` 之外的旧文档与 `openspec/` 归档中，**禁止重新引入旧插件管线或双存储实现**。

## 当前架构核心（不得违背）

1. **只有一个核心：`mcs.core.graph.Graph`**
   - 存储实现唯一：[`mcs/stores/graph_store.py`](mcs/stores/graph_store.py)（SQLite `APP_ID = 0x4D435332`）。
   - `create_mcs`、`Phase1Builder`、`MCSBuilder`、`MCS` 仅作为兼容门面，底层全部落到同一个 `Graph`。
   - `WritePipeline`、`QueryEngine`、`PluginManager`、`SQLiteStore`、`InMemoryStore`、`fanout_reducer`、`decide_hub`、`EDGE_MUTEX`、`MemoryStore`（单 worker 包装）均已删除。不要重建第二套写/查引擎或双写层。
   - 旧插件库（`storage_layout(path) == "plugin"`）**禁止就地打开写入或静默兼容**，只允许经 `mcs.core.migrate.migrate` / `python -m mcs migrate --source OLD --target NEW` 只读校验后从原文重建。

2. **数据模型与不变量**
   - **三类知识对象**：实体（`entity`）、事实（`fact`，至少连接一个实体：关系类两个以上，属性/偏好/规则类一个；无需关联事件）、事件（`event`，带时间依据，存入独立 `events` 表且触发器禁止 UPDATE）。不使用属性边，也不允许实体直连。
   - **语义参与关系与可见方向分离**：`fact_entities` 记录原始参与者，`adjacency` 记录当前可见有向出边。新增事实时双向写入；压缩/维护只能经替代路径校验后移除某一侧可见出边，不得删除参与关系；`undo` 可恢复裁边。事件不参与压缩。
   - **单空间隔离（多 universe 尚未实现）**：底层表保留 `universe` 字段（当前默认使用 `__reality__`），跨 universe 桥接与多 universe 产品能力未实现；不要将未实现的多 universe 功能当作现行特性承诺。同名不是自动合并的充分条件，向量相似度也不能单独决定身份。
   - **原文与坐标不可变**：抽取的名称、命题、事件时间和引用必须能逐字定位到来源；`documents`、`originals`、`evidence`、`endorsements` 分表存储。同 `(universe, doc, chunk)` 或 `(universe, name, version)` 内容变化必须报错或升版本，不得原地覆盖。
   - **索引与主写解耦**：主图提交不依赖向量服务成功；向量故障降级回关键词检索，任务保留在 `vector_jobs` 队列中等待 `reindex` / `refresh`。一跳向量超过 `min(8000, view_bytes)` UTF-8 字节时不截断编码（仅保留自身向量）。

3. **检索、预算与修订**
   - 查询由 `mcs_agent`（`MemoryAgent` + `focus.py` + `attention.py`）驱动。每轮围绕一个焦点，允许折叠/遗忘工作材料但必须可按 `R` 编号或来源恢复原文；不可截断当前展开的完整节点（超窗报 `node_overflow`）。
   - **请求预算守门**：`RequestBudget` 默认 `strict=True`（要求可信 `counter(payload) -> int`）；适配器在 SDK 边界调用 `guard()` / `settle()`，估算口径必须覆盖完整请求负载（系统指令、工具定义、消息封装、输出预留与余量）。
   - **修订留痕**：`Revisions`（`propose` / `review` / `decide` / `undo`）要求依据本轮原文证据并经独立复核或人工 `mcs revisions` 确认，默认查询不开启 `auto_revise`；`trace_path` 默认关闭。
   - **物理只读与实验状态**：`Graph(..., readonly=True)` / `Store(..., readonly=True)` 使用 SQLite URI `mode=ro` + `PRAGMA query_only=ON`，跳过 DDL 与 `capacity.install`。宿主驱动无密钥 MCP（预览）、四阶段 `step_ingest` 和 `auto_revise` 当前标为实验/预览性质；方向性压缩/`repartition` 与 `mcs revisions` 人工审批已大量投入评测（在线消融仍待补充，详见 `docs/known-issues.md`）。

## 目录速览

- `mcs/core/`：`graph.py`、`ingest.py`、`step_ingest.py`、`bulk.py`、`supplement.py`、`index.py`、`provenance.py`、`revisions.py`、`ranking.py`、`request_budget.py`、`capacity.py`、`llms/`（共享模型适配器、`bounded_chat`、`DEFAULT_BASE_URLS` 与追踪结构）、`config_env.py`、`doctor.py`、`quickstart.py`、`audit.py`、`inspection.py`、`migrate.py`、`contracts.py`、`builder.py`、`mcs.py`、`calibrated_estimator.py`、`checkpoint.py`、`errors.py`
- `mcs_cli.py`：顶层统一 `mcs` 控制台入口（`demo` / `serve` / `doctor` / `revisions` / `install-host` / `query` / `evaluate` / `ingest` / `migrate` 等），保持 `mcs/` 零反向依赖
- `mcs/stores/graph_store.py`：原生 SQLite 存储与触发器（支持 `readonly=True` 物理只读）
- `mcs/entities/`：`config.py`（兼容配置）、`decisions.py`（`IngestInput` 等）、`graph.py`
- `mcs/presets/phase1.py`：`create_mcs`、`Phase1Builder`、`NativeCapability`
- `mcs_agent/`：`loop.py`、`focus.py`、`attention.py`、`context.py`、`graph_tools.py`、`host_session.py`、`tools.py`、`builder.py`、`app.py`、`trace.py`、`llms/`
- `mcs_mcp/`：`server.py`（支持传统 `--config` YAML 与实验性 `--host-native` 无密钥双模式）、`installer.py`、`skills/mcs-memory/SKILL.md`
- `docs/`：权威现行文档见 `docs/INDEX.md`（退役旧文档与配图已从主分支移除，历史版本见 Git 记录）

## 已知边界（改代码前留意）

- **严格单向依赖**：`mcs_mcp → mcs_agent → mcs`；`mcs/` 禁止导入 `mcs_agent`、`mcs_mcp` 或 `bench`，`mcs_agent/` 禁止导入 `mcs` 私有符号（由 `tests/test_public_facade.py::test_package_dependency_boundaries_are_clean` 守门）。
- 无法映射到 `Graph` 的旧配置（自定义 import-path 插件、`prompt_overrides`、`auto_persist=False`、非默认 `max_rounds`/`max_accumulated_nodes`、独立读写模型）必须在 `MCSBuilder._validate()` 早失败，不得静默忽略。
- `openspec/specs/` 已按 `mcs-core==0.3.0` 收敛为 8 份权威规范（见 [`openspec/specs/INDEX.md`](openspec/specs/INDEX.md)）；旧插件时期规范已移至 `openspec/archive/legacy-specs/`，仅作历史参考。

## 工作与编码规范

- **先理解后动手**：修改前先读相关模块的实际代码，不凭旧文档或猜测推进。
- **代码与文档同步**：调整公开 API、配置、CLI 或架构时，同步更新 `README.md` 与 `docs/` 中对应唯一权威文档，避免多处复制定义。
- **所有 import 放在文件开头**：禁止在函数/分支中间新增 import（既有的懒加载仅限可选依赖或打破循环依赖）；按标准库、第三方库、项目内模块分组，组间空一行。
- **验证命令**（Windows PowerShell，仓库根目录）：
  ```powershell
  .venv\Scripts\python.exe -m pytest -q
  .venv\Scripts\python.exe -m pytest bench/tests -q
  .venv\Scripts\python.exe -m ruff check mcs mcs_agent mcs_mcp tests bench/tests mcs_cli.py
  .venv\Scripts\python.exe examples/quickstart.py
  $env:MCS_LLM_MODE='mock'; .venv\Scripts\python.exe examples/basic_usage.py
  $env:MCS_LLM_MODE='mock'; .venv\Scripts\python.exe examples/wiki_example.py
  ```
