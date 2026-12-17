# Design — unified-extract-events（清理收尾）

## 背景

LoCoMo 重建图实验（v13/v14，P1 lean 收紧）暴露**无收敛循环**：

- `_dispatch_merge` 语义合并 content 后，又调 `gen_summary` purpose 做**二次 LLM 压缩**（阈值 500 字触发）。
- `summary_regen` 维护插件用 `_content_len` 判断摘要槽是否过期（content 长度变 → 触发再生）。
- 二者互相触发：压缩改写 content → 长度变 → summary_regen 再生 → 下次合并再压缩……重建图时表现为构建不收敛。

content 长度的有界，本就该由 `merge_content`（语义合并那一步）一次保证——lean 是核心不变量对节点 content 的硬要求（活跃视图 ≤ T）。叠一层"阈值触发的二次压缩"是冗余，且其"改写 content"行为与 `summary_regen` 的"长度判据"耦合，破坏收敛。

> **范围**：本 change 原设计含「合并 ③+③b 抽三种 / 现实 content 事件进事件层 / anchor 扩现实 / 事实 vs 事件分清」（D1-D6）。经评测验证，single-hop 精度瓶颈改走 `agent-source-recall`（原文回溯）路线——归纳事实保持 lean、agent 按需回溯来源 chunk 原文核对精确措辞，不动抽取、不破不变量。D1-D6 搁置、不实施、不进 specs/。本 change 只归档已落地的清理。

## 决策

### D1: 删二次 LLM 压缩（content 长度归 merge_content 一步）

`_dispatch_merge` 完成语义合并后，MUST NOT 再调 `gen_summary` purpose 对 content 做压缩重写。原 `write_pipeline.py` 的 `gen_summary` 调用段移除（保留注释说明长度归 `merge_content`）。

- content 长度有界由 `merge_content` 这一ẻ步一次达成（语义合并即产出 lean content）。
- 消除"压缩改写 content → 触发 summary_regen"的耦合根因。

### D2: summary_regen 退出默认 write 链

`PHASE1_WRITE_PLUGINS` 不再含 `summary_regen`：

- content 长度已由 `merge_content` 保证，默认 write 链不需要 `summary_regen` 再维护摘要槽。
- 插件文件（`mcs/plugins/maintenance/summary_regen.py`）+ 注册表映射（`get_phase1_plugin_registry()`）**保留**——向后兼容、供显式 opt-in（调用方仍可在 `write_plugins` 显式加入时启用）。
- 摘要槽 `extensions["summary"]` 仍存在（`summary` shared 插件产生）；`summary_regen` 只是把"过期重生"作为默认行为，退出默认链后该重生不自动发生，不影响 lean（lean 由 content 本身守，不靠摘要）。

### D3: merge_content prompt + max_len 硬截断

`merge_content`（语义合并的 LLM purpose）强化为 content 长度的唯一出口：

- **prompt**：SYSTEM_PROMPT 明确指示产出精简合并 content（~24 token 上限），USER_TEMPLATE 约束。
- **硬截断兜底**：`merge_content(target, incoming, max_len=120)` 输出若 `len > max_len`，`merged[:max_len]` 截断（防 LLM 偶发超长）。
- prompt 是主、截断是兜——正常情况 prompt 即守 lean，截断只在 LLM 偶发不守 prompt 时兜底。

## 风险与权衡

- **lean 不破**：content 由 `merge_content` prompt + 截断一次保证（~24 token / ≤120 字符），活跃视图 ≤ T 不变。
- **向后兼容**：`summary_regen` 不删（opt-in 保留）；旧库摘要槽仍可读（`summary` shared 插件未动）。
- **不收敛循环消除**：删二次压缩即切断"压缩 ↔ summary_regen"互相触发的根因。
- **D1-D6 搁置的代价**：合并抽取 / 现实事件进层 / 事实 vs 事件分清不实施——single-hop 精度提升改由 `agent-source-recall` 原文回溯承担（不依赖改抽取）。

## 影响面

- `merge-content-compaction` spec：REMOVED「merge 后 content 超阈值时自动 LLM 压缩」+ ADDED「merge_content 一步保证 content lean」。
- `mcs-presets` spec：MODIFIED「Phase1 默认插件分配」（write_plugins 去 summary_regen）+ ADDED「summary_regen 退出默认 write 链」。
- 代码（均已落地）：`merge_content` 截断（`content_merge.py`）、`_dispatch_merge` 删压缩（`write_pipeline.py`）、`summary_regen` 移出默认（`config.py` / `phase1.py`）、`summary_regen` 判据修复（`summary_regen.py`）。
