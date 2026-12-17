## Why

LoCoMo 重建图实验（v13/v14，配合 P1 lean 收紧）暴露一个**无收敛循环**：`_dispatch_merge` 在语义合并后又调 `gen_summary` purpose 对 content 做**二次 LLM 压缩**，而 `summary_regen` 维护插件用 content 长度判断摘要是否过期——

> 压缩覆盖 content → 长度变化 → `summary_regen` 判定摘要过期 → 再生摘要 →（合并时）再压缩……

content 长度本就该由 `merge_content` **一步**保证（语义合并即产出 lean content）。叠一层"阈值触发的二次压缩"既多余、又与 `summary_regen` 的长度判据互相触发、不收敛。

本 change 收尾这层冗余：删二次压缩、`summary_regen` 退出默认 write 链、`merge_content` 加 `max_len` 硬截断兜底 + 强化 prompt（~24 token 上限）。

> **范围说明**：本 change 早期设计还含「合并 ③+③b 抽三种节点 / 现实 content 事件进事件层 / anchor 扩现实 / 事实 vs 事件分清」（原 D1-D6）。该「改抽取」路线经评测验证后被**搁置**——single-hop 精度瓶颈改走 `agent-source-recall`（原文回溯）路线解决（归纳事实保持 lean、按需回溯来源 chunk 原文，不冲击核心不变量）。本 change 仅归档**已落地的清理部分**，D1-D6 不实施、不进 specs/。

## What Changes

- **删二次 LLM 压缩**：`_dispatch_merge` 不再在语义合并后调 `gen_summary` 压缩 content（`write_pipeline.py` 原 `gen_summary` 调用位移除）。
- **`summary_regen` 退出默认 write 链**：`PHASE1_WRITE_PLUGINS` 不再加载 `summary_regen`；插件类与注册表保留（供显式 opt-in）。
- **`merge_content` 一步保证 lean**：prompt 强化 ~24 token 上限 + `max_len`（默认 120 字符）硬截断兜底——content 长度有界由语义合并这一步一次达成，不依赖阈值触发的二次压缩。

## Capabilities

### Modified
- `merge-content-compaction`：删二次压缩 requirement（原「merge 后 content 超阈值时自动 LLM 压缩」整体移除）；新增 `merge_content` 一步保证 lean（prompt + 硬截断、无二次 LLM）requirement。
- `mcs-presets`：`Phase1 默认插件分配` 的 write_plugins 不再含 `summary_regen`；新增 `summary_regen 退出默认 write 链` requirement（插件类与注册表保留）。

## Impact

- **lean 不变量不破**：content 由 `merge_content` prompt（~24 token）+ `max_len` 硬截断一次保证，活跃视图 ≤ T 不受影响。
- **消除无收敛循环**：不再有"压缩覆盖 content → summary_regen 检测长度变 → 再生 → 再压缩"的互相触发。
- **少 LLM**：每次 merge 不再偶发 `gen_summary` 压缩；默认 ingest 链不再跑 `summary_regen`（-N/ingest）。
- **向后兼容**：`summary_regen` 插件文件 + 注册表映射保留，显式加入 `write_plugins` 时仍生效。
- **已全部落地**：代码与测试在本次实验中已实施（`merge_content` 截断 / `_dispatch_merge` 删压缩 / `summary_regen` 移出默认 / 相关测试同步）。
