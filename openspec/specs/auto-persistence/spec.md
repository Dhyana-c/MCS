## Purpose
规定写入管线在图更新后自动持久化变更，通过 auto_persist 配置开关控制是否执行增量落盘，落盘失败不阻塞返回。
## Requirements
### Requirement: 写入管线在图更新后自动持久化变更

WritePipeline SHALL 在阶段 ⑥ 压缩判定完成后执行阶段 ⑦ 自动落盘：将 `ctx.changed` 中的节点及关联边增量持久化到 StorageInterface。

#### Scenario: 每次 ingest 触发落盘

- **WHEN** WritePipeline.ingest() 完成阶段 ⑤ 图更新并产生 `ctx.changed`（非空）
- **THEN** 框架 MUST 对 changed 中经原地 mutation 改动的节点显式 mark_node_dirty()，并经 flush_changes() 一次性把脏节点/脏边/删除增量持久化并提交（add_node/add_edge/delete 由 store 自动跟踪，无需显式 mark）

#### Scenario: changed 为空时跳过落盘

- **WHEN** 阶段 ⑤ 产生空的 `ctx.changed`（如所有 decision 为 no_op）
- **THEN** ctx.changed 为空时框架 MUST 不对 changed 节点发起持久化；但阶段 ⓪ 规则入库的 event/source 节点仍随本次 flush_changes() 落盘（记录行为已发生）

#### Scenario: 边落盘覆盖新增边

- **WHEN** 阶段 ⑤ 的 create 动作创建了节点 N 并通过 edges_to 连接到锚点 A
- **THEN** 阶段 ⑦ MUST 持久化边 (N, A)；若 A 也在 changed 中，边 MUST 只落盘一次

#### Scenario: 落盘失败不阻塞返回

- **WHEN** `flush_changes()` 抛出异常（如磁盘满、连接断开）
- **THEN** 框架 MUST 捕获异常并记录警告；ingest MUST 正常返回 WriteContext（不抛异常到调用方）

---

### Requirement: MCSConfig 支持 auto_persist 配置开关

MCSConfig SHALL 提供 `auto_persist: bool` 字段，默认值为 True。WritePipeline 在阶段 ⑦ 检查该开关决定是否执行落盘。

#### Scenario: auto_persist=True 时落盘

- **WHEN** config.auto_persist == True 且 self.store 为已初始化的 SQLiteStore（conn 非 None）
- **THEN** WritePipeline MUST 执行阶段 ⑦ 落盘

#### Scenario: auto_persist=False 时跳过落盘

- **WHEN** config.auto_persist == False
- **THEN** WritePipeline MUST 跳过阶段 ⑦，直接返回 WriteContext

#### Scenario: 无 StorageInterface 时跳过落盘

- **WHEN** config.auto_persist == True 但 self.store 不是已初始化的 SQLiteStore（或 conn 为 None）
- **THEN** WritePipeline MUST 静默跳过阶段 ⑦（非 SQLiteStore 无增量持久化能力）

---

### Requirement: MCS 启动时自动加载已有数据

`MCSBuilder.build()` SHALL 在所有插件初始化完成后检查 StorageInterface。若存在且 Store 中无节点，则调用 `storage.load()` 填充 store。

#### Scenario: 图为空时自动加载

- **WHEN** `MCSBuilder.build()` 完成插件初始化，store.get_all_nodes() 返回空列表，且 StorageInterface 已注册
- **THEN** 框架 MUST 调用 storage.load() 并将返回的数据加载到 store

#### Scenario: 图已有数据时不加载

- **WHEN** `MCSBuilder.build()` 时 store 已有节点（如手动 pre-populated）
- **THEN** 框架 MUST 不调用 storage.load()，保留现有内存数据

#### Scenario: 加载失败时继续构建

- **WHEN** storage.load() 抛出异常（如文件不存在、损坏）
- **THEN** 框架 MUST 捕获异常并记录警告；build MUST 正常完成（不抛异常）

#### Scenario: 加载后重建索引

- **WHEN** storage.load() 成功加载节点
- **THEN** 框架 MUST 对所有注册的 IndexPlugin 调用 `build(store)` 重建索引

---

### Requirement: 写流程增加第七阶段定义

WritePipeline spec SHALL 扩展为 7 阶段管线：① 前置插件链 → ② 关联节点定位 → ③ 概念提取 → ④ 关系判定 → ⑤ 图更新 → ⑥ 压缩判定插件链 → ⑦ 自动落盘。

#### Scenario: 7 段顺序固定

- **WHEN** 调用 WritePipeline.ingest(text)
- **THEN** 框架 MUST 按 ①→②→③→④→⑤→⑥→⑦ 顺序执行；任何插件不得调整段的顺序

#### Scenario: ⑦ 在 ⑥ 之后执行

- **WHEN** 阶段 ⑥ 压缩插件链执行完成
- **THEN** 框架 MUST 执行阶段 ⑦ 自动落盘；⑦ MUST 是最后一个阶段

---

### Requirement: 持久化必须保真 round-trip

Persisted node extension data SHALL survive a save→load round-trip in a directly usable form (typed/dict), not as stringified reprs.

#### Scenario: 扩展数据 round-trip 后可用

- **WHEN** 一个带 `source_tracking`（含 `Source` 记录）的节点经 `flush_changes` 落盘，随后由 `load()` 读回
- **THEN** 读回节点的 `extensions["source_tracking"]["sources"]` MUST 是结构化记录（dict/Source），消费方 MUST 能直接取到 `doc_id` 等字段（MUST NOT 是 `"Source(...)"` 字符串）

#### Scenario: 向后兼容历史字符串格式

- **WHEN** `load()` 遇到历史 db 中以字符串化 `Source(...)` 形式存储的来源
- **THEN** 框架 MUST 容忍并正确还原其字段（如解析出 `doc_id`），使既有 db 无需重建即可复用

---

### Requirement: 持久化变更必须提交且可被独立读取

Each ingest's persisted nodes/edges SHALL be committed promptly, so an independent reader sees them and no in-flight data is lost on shutdown.

#### Scenario: 每次 ingest 后提交

- **WHEN** 一次 ingest 的阶段 ⑦ 落盘了 `ctx.changed` 的节点与边
- **THEN** 框架 MUST 在该次落盘后提交（commit），使另一个独立连接能读到这些节点/边

#### Scenario: shutdown 不丢最后一块

- **WHEN** 连续多次 ingest 后正常 shutdown
- **THEN** 所有已成功 ingest 的块对应的节点 MUST 已提交持久化（MUST NOT 丢失最后一次 ingest 的变更）

---

### Requirement: 续跑无空洞（幂等标记与落盘一致）

The idempotency marker for a chunk SHALL be written only after that chunk's nodes are successfully persisted, so resume never skips a chunk whose nodes were not stored.

#### Scenario: 成功后才标记已摄入

- **WHEN** 一个 `(doc_id, chunk_id)` 块走完写入管线并成功落盘
- **THEN** 框架 MUST 此时才把该块记入 `document_chunks`（去重检查仍可在前置阶段读取该表）

#### Scenario: 出错的块续跑会重试

- **WHEN** 某块在落盘前因异常中断（未成功持久化其节点）
- **THEN** 该块 MUST NOT 被标记为已摄入；续跑时框架 MUST 重新摄入该块（不留图空洞）

### Requirement: document_chunks 存原文 chunk 供 agent 回溯

`document_chunks` 表 SHALL 新增 `content TEXT` 列，存原文 chunk 文本，供记忆 agent 经 `read_source` 按需回溯（绕开 `extract_concepts` lean 归纳丢精度，不冲击核心不变量——原文不入图节点活跃视图常驻、仅按需调取单个 chunk）。`content` 与既有 `content_hash` 同表同事务写入，由 `IdempotencyCheckPlugin.record_ingested` 在 mark-on-success 时机（块节点成功持久化之后）连同 hash 一并写入。

- **新建库**：`SourceTrackingPlugin.auxiliary_tables()` 的 `CREATE TABLE document_chunks` 语句 SHALL 含 `content TEXT` 列（NULL 允许、向后兼容）。
- **旧库迁移**：`CREATE TABLE IF NOT EXISTS` 对既存表是 no-op、不会追加新列；`SourceTrackingPlugin.initialize` SHALL 检测 `document_chunks` 是否缺 `content` 列，缺失则 `ALTER TABLE document_chunks ADD COLUMN content TEXT` 补齐（幂等、已有列不重复加）。补列 MUST 在任何原文回溯读之前完成；失败仅告警——回溯降级「原文未存」（旧库需重建图才记原文）。
- **记录原文**：`IdempotencyCheckPlugin.preprocess` SHALL 把本次摄入的原文 chunk text 暂存到 `ctx.metadata["_pending_source_text"]`；`WritePipeline._mark_ingested_if_success` SHALL 在块成功落盘后取该暂存值、经 `record_ingested(doc_id, chunk_id, content_hash, text)` 写入 `document_chunks.content`（与 hash 同 INSERT / 同事务、同 mark-on-success 时机）。

#### Scenario: 新建库 document_chunks 含 content 列

- **WHEN** 以扩展集含 `source_tracking` 新建 SQLite 库
- **THEN** `document_chunks` 表 MUST 含 `content TEXT` 列
- **AND** 新建库 MUST NOT 触发 ALTER 补列

#### Scenario: 旧库缺 content 列则 ALTER 补齐（幂等）

- **WHEN** 打开一个 `document_chunks` 表无 `content` 列的旧库（`SourceTrackingPlugin.initialize`）
- **THEN** 系统 MUST 检测到缺列并 `ALTER TABLE document_chunks ADD COLUMN content TEXT`
- **AND** 已有 `content` 列时再调 MUST NOT 重复 ALTER、不报错（幂等）
- **AND** 补列 MUST 在原文回溯读之前完成

#### Scenario: 补列失败降级（不阻塞）

- **WHEN** ALTER 补列抛异常（如只读库）
- **THEN** 系统 MUST 仅告警、MUST NOT 抛异常阻塞构建
- **AND** 原文回溯降级「原文未存」

#### Scenario: record_ingested 记原文（mark-on-success）

- **WHEN** 一个 `(doc_id, chunk_id)` 块走完写入管线并成功落盘
- **THEN** `record_ingested` MUST 此时把 chunk 原文 text 连同 content_hash 写入 `document_chunks.content`（独立 INSERT 与独立 commit，紧随 _run_persist 的 flush_changes 之后；两次 commit 均在 _mark_ingested_if_success 内完成）
- **AND** 出错 / 中断未落盘的块 MUST NOT 写入 `document_chunks`（含 content），续跑重试（与「续跑无空洞」mark-on-success 同时机）

#### Scenario: 暂存原文透传管线

- **WHEN** `IdempotencyCheckPlugin.preprocess` 处理带 `doc_id` / `chunk_id` 的摄入
- **THEN** MUST 把原文 text 暂存到 `ctx.metadata["_pending_source_text"]`
- **AND** `WritePipeline._mark_ingested_if_success` MUST 取该暂存值传给 `record_ingested`（无暂存值时传空串、不阻塞）

#### Scenario: 旧库 content 为 NULL 降级回溯

- **WHEN** agent 对一个 `content` 列为 NULL 的旧库 chunk 调 `read_source`
- **THEN** 回溯 MUST 返回降级提示（「原文未存、需重建图」），MUST NOT 抛异常、MUST NOT 编造原文

