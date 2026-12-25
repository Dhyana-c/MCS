# 常见问题（FAQ）

[文档索引](INDEX.md) · [核心理念](concepts.md) · [图模型与建图](graph.md) · [迁移与兼容边界](migration.md)

## 通用

### MCS 是什么？

MCS（Maximum-Context Subgraph）是一个基于原生 `Graph` 内核、带原文溯源的长期记忆与多跳检索系统。它把文本抽取为**实体、事实与事件**，维护可恢复的文档版本和字符坐标，并由 `mcs_agent` 在有限上下文窗口内按焦点逐步检索、回读原文与交付带引用回答。详见[核心理念](concepts.md)。

### MCS 查询返回什么？

- 调用 `agent.chat(question)` 返回带证据引用的自然语言答复，同时可通过 `on_trace` 获取 `ChatTrace`（含 `observations`、`source_flow`、`used_refs`、`evidence` 和文档排名）。
- 直接调用 `Graph` 原语（`search`、`associate`、`find_path`、`events_for`、`timeline`、`recall`、`read_source`）返回带 `[id:...]` 的结构化文本或证据元数据。
- 旧版的固定 `MCS.query()` 和 `Subgraph` 返回值已退役。

### 为什么支持本地向量检索，但不强依赖向量服务？

可选的本地 BGE-M3 向量服务（`http://127.0.0.1:11345/v1/embeddings`）用于提升消歧候选召回和一跳混合检索排序；但主图写入不依赖向量服务成功，查询遇到服务故障时会自动退回关键词检索，写入任务保存在 `vector_jobs` 队列等待 `reindex`。详见[图模型与建图](graph.md#一跳索引与整组读取)。

## 图模型与维护

### 为什么事实是独立节点，而不是带属性的边？

模型需要完整读取关系含义、条件、否定和适用范围，且事件需要引用事实、修订需要留痕。因此 MCS 规定**事实必须作为独立节点（至少连接一个实体：关系类两个以上，属性/偏好/规则类一个）**，不使用属性边，也不允许实体直连。

### 压缩裁边会不会丢失事实？

不会。[`graph_store.py`](../mcs/stores/graph_store.py) 把原始参与关系（`fact_entities`）和当前可见导航方向（`adjacency`）分开保存。压缩只有在替代路径通过语义审核和事务校验后才移除某一侧出边；`graph.associate(id, complete=True)` 仍可查原始参与者，且 `graph.store.undo(src)` 可恢复裁边。事件不参与压缩。

### 为什么默认不开 `auto_split` 和 `auto_revise`？

两者都会增加额外的 LLM 调用并修改数据库。默认关闭是为了让查询保持只读、成本可控，需要时再通过 `--auto-split` / `--auto-revise` 或 Python 参数显式开启。

## 使用与兼容

### 需要 API key 吗？

可以先不配 key 运行离线演示（`python -m mcs demo`）和 mock 示例（`MCS_LLM_MODE=mock`），或者使用本地 Ollama 后端。使用 DeepSeek / Claude / OpenAI 等远端模型时需要设置对应的 API key（CLI 默认读取 `.env`，可设 `MCS_NO_DOTENV=1` 禁用）。

### 为什么直接 `create_agent(...)` 或 `create_mcs(...)` 调用模型时报错缺少请求计数器？

`RequestBudget` 默认启用 `strict=True`（防止低估真实 token 导致越界），未传 `counter` 时会在首次调用前拒绝发送。本地试验请显式传入 `budget=RequestBudget(strict=False)`（CLI 使用 `--allow-estimate`）。详见[多跳检索与上下文管理](retrieval.md#严格计数估算与累计开销)和[已知问题](known-issues.md)。

### 旧插件数据库能直接打开吗？

不能。原生 `Graph` 使用 `APP_ID = 0x4D435332` 区分布局，检测到旧插件库会拒绝打开写入。请先用 `python -m mcs migrate --allow-estimate --source OLD.db --target NEW.db` 做只读重建迁移，详见[迁移与兼容边界](migration.md)。

### 数据如何持久化？

原生 `Graph` 默认使用 SQLite，每次 `ingest` 在单事务内同步提交，不需要手动 `save_full`。退出前调用 `shutdown()` 幂等关闭连接。

## 评测

### 应该先看 Hit@10 还是 all_hit@10 / 引用覆盖？

`Hit@10` 只要求至少命中一篇标准文档，在多跳题上容易掩盖漏证问题。建议同时关注 **Recall@10**、**前十找齐率（`all_hit@10`）**、**引用文档找齐率**、**标准证据句召回率**以及独立的答案判分。详见[评测与能力边界](evaluation.md)。
