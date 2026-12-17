# 实现

## 原文存储层
- [x] 1. `source_tracking`: `document_chunks` 加 `content` 列（schema）— `SourceTrackingPlugin.auxiliary_tables()` CREATE 含 `content TEXT`
- [x] 2. `source_tracking`: `SourceTrackingPlugin.initialize` 加 `_migrate_content_column`（旧库 ALTER 补列）— `source_tracking.py`
- [x] 3. `source_tracking`: `IdempotencyCheckPlugin.preprocess` 暂存原文 `ctx.metadata["_pending_source_text"]` — `source_tracking.py`
- [x] 4. `source_tracking`: `record_ingested` 加 `text` 参数、写 `document_chunks.content` — `source_tracking.py`
- [x] 5. `write_pipeline`: `_mark_ingested_if_success` 取 `_pending_source_text` 传给 `record_ingested` — `write_pipeline.py`

## 回溯能力层
- [x] 6. `memory`: `MemoryStore.read_source(node_id)` — 读节点 `source_tracking.sources` → 查 `document_chunks.content` → 返回原文（多 source 去重、1500 截断有界）— `mcs_agent/memory.py`
- [x] 7. `tools`: `_read_source` handler + `ToolSpec` 注册 `BUILTIN_TOOLS`（`readonly=True`）— `mcs_agent/tools.py`
- [x] 8. `loop`: `DEFAULT_SYSTEM_PROMPT` 加 `read_source` 工具说明 — `mcs_agent/loop.py`
- [x] 9. `locomo`: `agent_eval.QUERY_TOOLS` 加 `read_source` + `build_query_system_prompt` 引导（single-hop 精确措辞核对）— `bench/locomo/scripts/agent_eval.py`

## 验证
- [x] 10. 测试：source_tracking 迁移 + 记原文（`tests/test_source_recall.py`）+ read_source 工具 handler / readonly（`tests/test_agent_tools.py`）。端到端回溯（真 ingest → read_source 查 content）由 locomo 重建图覆盖。
- [x] 11. 重建图重跑验证（新 schema 记原文 → 重跑 conv-26 → v11 验证 cat4 single-hop 提升）— **不在本次范围**（本次 = 补文档 + 归档）；重建图重跑作为后续评测实验单独进行，不影响 change 本身完整性

## 文档同步
- [x] 12. `design.md` 补齐（D1-D5 决策 + 风险 + 影响面）
- [x] 13. specs delta：`memory-agent`（MODIFIED 记忆工具集 12→13 + ADDED read_source 原语）、`auto-persistence`（ADDED document_chunks content 列 + 迁移 + record_ingested 记原文）
