# 迁移与兼容边界

[文档索引](INDEX.md) · [架构总览](architecture.md) · [API 参考](api-reference.md) · [配置说明](configuration.md)

提交 `47c2169` 将 MCS 整体统一到单一原生 `Graph` 内核（SQLite `APP_ID = 0x4D435332`）。新版本**不提供双写、双引擎或旧插件库在线读写模式**；旧插件库必须通过一次性、只读源库的重建迁移命令导入。

## 1. Python 接口兼容矩阵

### 保留并映射到原生 `Graph` 的接口

| 接口 | 当前落点 | 变化要点 |
|---|---|---|
| `create_mcs(...)` / `Phase1Builder` / `MCSBuilder` | `MCS(Graph)` | 保留工厂名和可映射参数，不再实例化旧插件；`budget` 默认 `RequestBudget(strict=True)` |
| `MCS.ingest(str \| IngestInput, **metadata)` | `Graph.commit_structured` | 返回 `WriteContext` 形状，真实 ID 在 `ctx.native_result`（旧集合字段刻意留空） |
| `MCS.run_compaction(changed_nodes)` | `Graph.maintain(apply=True, centers=...)` | 返回 `dict` |
| `MCS.run_maintenance(force=False)` | `Graph.maintain(apply=force)` | 返回 `dict`（旧版返回 `list[str]`）；默认干跑，`force=True` 才执行付费维护 |
| `MCS.search` / `associate` / `find_path` / `read_source` 等 | `__getattr__` 转发到 `Graph` | 无第二套查询引擎 |
| `create_agent(...)` / `AgentBuilder` | `MemoryAgent(Graph)` | 旧 `storage="plugin"` 报错；原生参数默认 `allow_learn=False`，旧 `llm_*` 参数默认 `True` |
| `get_phase1_plugin_registry()` | `dict[str, NativeCapability]` | 仅返回能力说明元数据，不再返回可实例化插件类 |
| `MCSConfig.from_file(path)` | YAML 解析 + `MCSBuilder` 校验 | 保留 `${VAR}` 插值和两层深合并，构建期拒绝无法映射的旧选项 |

### 已删除或调用即报错的接口

- **方法与属性（调用/访问抛 `NotImplementedError`）**：`MCS.register_plugin`、`MCS.register_shared_plugin`、`MCS.unregister_plugin`、`MCS.get_plugin`、`MCS.write_pipeline`、`MCS.query_engine`、`MCS.write_manager`、`MCS.read_manager`，以及 `Phase1Builder.get_plugin_class("module:attr")`。
- **已删除模块 / 类**：`mcs/core/write_pipeline.py`、`mcs/core/query_engine.py`、`mcs/core/plugin.py`、`mcs/core/plugin_manager.py`、`mcs/core/store.py`、`mcs/core/token_budget.py`、`mcs/core/context_renderer.py`、`mcs/core/content_merge.py`、`mcs/interfaces/*`、`mcs/plugins/*`、`mcs/prompts/*`、`mcs/stores/in_memory.py`、`mcs/stores/sqlite_store.py`、`mcs_agent/memory.py`（`MemoryStore`）。
- **包边界与 CLI 调整**：`mcs` 不再导出 `create_agent`（请改用 `from mcs_agent import create_agent`）；Agent 查询/评测 CLI 已移至 `python -m mcs_agent query` / `evaluate`（`python -m mcs` 仅保留纯图操作，不含 `mcs_agent` 依赖）；共享 LLM 适配器与 `bounded_chat` 已下沉至 `mcs.core.llms`（`mcs_agent.llms` 保留兼容再导出）。
- **Agent 工具**：`split`、`merge`、`get_cross_universe_edges`、`link_cross_universe` 已由 `configure_graph_tools()` 从原生 Agent 工具集移除。

## 2. 配置兼容边界

`MCSBuilder._validate()` 对以下旧配置执行早失败（抛 `NotImplementedError` 或 `ValueError`）：

- 任意自定义插件或 import-path 插件；
- `prompt_overrides` 非空；
- `auto_persist=False`；
- `max_rounds != 5` 或 `max_accumulated_nodes != 1000`；
- `read_llm != write_llm` 或 `write_llm` 不在 `deepseek_llm` / `claude_llm` / `ollama_llm` 中；
- 除 LLM 插件与 `sqlite_storage` 之外的非空 `plugin_configs` 段；
- LLM 配置中除 `model`、`api_key`、`base_url`、`auth_token`、`think` 之外的未知键。

详见[配置说明](configuration.md)。

## 3. 旧插件数据库迁移

### 前置条件

1. 停掉所有写旧库的进程并**另存旧库备份**。
2. 在当前环境配置 `MCS_MODEL` 和 `MCS_API_KEY`（及可选 `MCS_BASE_URL` / `MCS_AUTH_TOKEN`）。CLI `migrate` 支持 `deepseek`、`openai`、`claude`、`ollama`，并支持 `--vectors`、`--thinking`、`--window`、`--working`、`--output`、`--total`。

### 执行命令

```powershell
.venv\Scripts\python.exe -m mcs migrate `
  --allow-estimate `
  --source path/to/old_plugin.db `
  --target path/to/new_native.db `
  --checkpoint path/to/migrate_checkpoint `
  --provider deepseek `
  --model deepseek-chat
```

CLI 需要显式指定 `--allow-estimate`。Python 的 `mcs.core.migrate.migrate` 默认严格计数，传入 `budget=RequestBudget(counter=...)` 或使用已配置预算的 Graph。

### 是否调用 LLM 与消耗 token？

**会。** 迁移**不会直接复制旧节点和旧边**，而是：

1. 以 SQLite 只读模式（`?mode=ro`）打开旧库，校验 `PRAGMA integrity_check` 并计算迁移前 SHA-256；
2. 从 `document_chunks` 读取原文并核对 `content_hash`，结合 `nodes.extensions_json.source_tracking` 推导每个分块的唯一 `universe`；
3. 对校验通过的每个分块重新调用 `Graph.ingest(...)`，**经 LLM 重新抽取实体、事实、事件并构建原生证据坐标**，因此 token 消耗量约等同于对旧库所有有效分块重跑一次建图；
4. 缺失正文、哈希不符或 `universe` 不唯一/有歧义的分块会被写入 `chunks_skipped` 并附带原因，不伪造迁移成功；
5. 不复制旧拓扑；报告中的 `legacy_nodes_not_converted` 明确标出旧节点数。

## 4. 校验、续跑与回滚

- **断点恢复**：新检查点绑定目标库身份。恢复时逐块核对已完成记录的来源、哈希和正文，旧检查点通过校验后升级。目标库丢失、被替换或数据回退时停止。请恢复对应的库和检查点，或指定全新目标和检查点重新迁移。
- **校验产物**：完成后在 `checkpoint/report.json` 输出 `source_sha256`、`source_wal_sha256`、`source_unchanged`、`chunks_verified`、`chunks_migrated`、`chunks_replayed`、`chunks_skipped`、`source_samples_verified`、`target_integrity` 和 `legacy_nodes_not_converted`；同时执行目标库 `integrity_check`、`foreign_key_check`、源库（含存在时的 `-wal` 侧车文件）迁移前后 SHA-256 比对以及跨页完整分块抽样。
- **断点续跑**：中断后使用相同的 `--source`、`--target` 和 `--checkpoint` 重跑，已完成的块会被跳过并保留累计 `migrated` / `replayed` 计数；纯续跑同样会从目标库抽样核验原文；已完成但尚未更新 checkpoint 的重复块计入 `chunks_replayed`。
- **禁止混写**：目标库若已存在且非空，必须存在匹配的 `checkpoint/state.json`，否则拒绝合并写入。
- **回滚方式**：旧库全程以只读方式打开，切流前可随时退回旧库。一旦新库产生新的写入，不能简单丢弃新库回到旧库，应先停写并单独导出新提交数据。
