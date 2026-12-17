# 实现

> **范围调整**：原 D1-D6（合并 ③+③b 抽三种 / 现实 content 事件进层 / anchor 扩现实 / 事实 vs 事件分清）经评测验证后**搁置**——single-hop 精度瓶颈改走 `agent-source-recall`（原文回溯）路线。本 change 仅归档**已落地的清理部分**（D7）。

## 已落地（清理冗余压短 — D7）

- [x] 1. `merge_content` prompt 强化 + `max_len` 硬截断兜底（lean content 唯一出口）— `mcs/prompts/merge_content.py`（SYSTEM_PROMPT ~24 token 上限、`USER_TEMPLATE`）、`mcs/core/content_merge.py`（`merge_content(max_len=120)` 超长 `merged[:max_len]`）
- [x] 2. 删 `_dispatch_merge` 的 `gen_summary` 二次压缩段（消除压缩↔summary_regen 无收敛循环）— `mcs/core/write_pipeline.py`（`_apply_merge` 末尾，原 `gen_summary` 调用位改为注释说明长度归 `merge_content`）
- [x] 3. 移除 `summary_regen` 默认加载（`PHASE1_WRITE_PLUGINS` 不再挂 summary_regen）— `mcs/presets/phase1.py`（注册表 + docstring 清 `summary_regen`）、`mcs/plugins/maintenance/summary_regen.py`（保留为 opt-in 类）
- [x] 4. 撤 summary_regen 哈希判据（content_hash → content_len 收敛修复）— `mcs/plugins/maintenance/summary_regen.py`（`_needs_summary` 改用 `slot["_content_len"]` 与 `len(node.content)` 比对）
- [x] 5. 相关测试随上述改动同步（merge 截断 / summary_regen 判据 / 压缩删除后无回归）— `tests/test_content_merge.py`、`tests/test_pipeline_write.py`、`tests/test_decision_apply.py`

## 搁置（改走 agent-source-recall 路线，不实施）

- [~] ~~6. `extract_concepts` prompt 扩三种抽取（概念/事实/事件）~~ — 搁置：原文回溯替代改抽取
- [~] ~~7. `extract_concepts` parse 扩 `ConceptDraft | EventDraft` union~~ — 搁置
- [~] ~~8. 合并 ③ + ③b 为一次 LLM 调用~~ — 搁置
- [~] ~~9. 现实 content 引用事件进事件层~~ — 搁置：载重 + lean 约束下，改由 read_source 按需回溯原文
- [~] ~~10. 事件 timestamp anchor / unknown 规则扩现实~~ — 搁置
- [~] ~~11. 载重验证：现实事件进层后核心 `get_relations` 过滤事件边~~ — 随 9 搁置
- [~] ~~12. 测试：合并抽取 / 事实 vs 事件 / 现实 content 事件 / timestamp~~ — 随 6-11 搁置

## 文档同步

- [x] 13. 本 proposal/design/tasks 已收窄到清理部分（D1-D6 搁置说明 + 影响面更新）
- [x] 14. delta requirement 标题与 base 逐字匹配已核对：`merge-content-compaction` REMOVED「merge 后 content 超阈值时自动 LLM 压缩」= base spec line 9；`mcs-presets` MODIFIED「Phase1 默认插件分配」= base spec line 75、ADDED「summary_regen 退出默认 write 链」为新 requirement
