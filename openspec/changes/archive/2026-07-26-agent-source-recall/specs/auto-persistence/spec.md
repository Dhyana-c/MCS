## ADDED Requirements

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
- **THEN** `record_ingested` MUST 此时把 chunk 原文 text 连同 content_hash 写入 `document_chunks.content`（同 INSERT、同事务）
- **AND** 出错 / 中断未落盘的块 MUST NOT 写入 `document_chunks`（含 content），续跑重试（与「续跑无空洞」mark-on-success 同时机）

#### Scenario: 暂存原文透传管线

- **WHEN** `IdempotencyCheckPlugin.preprocess` 处理带 `doc_id` / `chunk_id` 的摄入
- **THEN** MUST 把原文 text 暂存到 `ctx.metadata["_pending_source_text"]`
- **AND** `WritePipeline._mark_ingested_if_success` MUST 取该暂存值传给 `record_ingested`（无暂存值时传空串、不阻塞）

#### Scenario: 旧库 content 为 NULL 降级回溯

- **WHEN** agent 对一个 `content` 列为 NULL 的旧库 chunk 调 `read_source`
- **THEN** 回溯 MUST 返回降级提示（「原文未存、需重建图」），MUST NOT 抛异常、MUST NOT 编造原文
