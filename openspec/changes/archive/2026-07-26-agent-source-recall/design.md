# Design — agent-source-recall

## 背景

LoCoMo conv-26 诊断（2026-07-24，收尾轮 bug 修复后 v9=57.7%）实证：**single-hop（cat4，70/194 = 36% 题量）正确率仅 44%，是 overall 冲 80% 的最大拖累**。深挖失分 case（cat4-3）定位到**结构性根因**，非 prompt 微调可解：

- gold 精确措辞（「Jessica thinks Sarah is doing something amazing / will be an awesome mom」）**已在图里**——存在摄入事件节点 content（会话原文 `[1:14 pm 25 May] Jessica: ...`）。
- 但 `extract_concepts` 把它**归纳成 lean 事实**（`Jessica wishes Sarah the best on her adoption journey`，~24 token）——丢 gold 措辞。lean 是核心不变量要求（content ≤ ~24 token 才能活跃视图 ≤ T）。
- agent 检索到归纳事实，**不回溯原文**（载重命根禁核心反查同 universe 事件 + toolset 锁单 universe）→ 答不准。

**三条死路**（均已实证排除）：
1. 多次抽取 / self-consistency：每次都压成 lean 归纳，是精度问题非召回问题。
2. 放宽 fact content lean：直接冲击核心不变量。
3. 靠事件节点原文：载重命根禁止核心反查同 universe 事件（防事件漏回核心撑爆活跃视图）。

**解法 = 原文按需回溯**：agent 检索到归纳事实后，经 `source_tracking` 回溯来源 chunk **原文**拿精确措辞。事实仍 lean（不变量不破），原文不入活跃视图常驻、按需调取（有界）。

**缺口**：`document_chunks` 表（`source_tracking.py`）只存 `content_hash`，不存原文文本——回溯无原文可查。本 change 首要补此。

## 决策

### D1: 原文回溯路线（不动抽取、不破不变量）

不改 `extract_concepts`（lean 是不变量）、不放宽 fact content lean、不靠事件节点原文（载重命根）。改加 `read_source` 工具——agent 检索到 lean 归纳事实后，按需回溯来源 chunk 原文核对精确措辞。

- 事实节点 content 仍 lean（活跃视图 ≤ T 不变）。
- 原文存 `document_chunks`（独立表），仅 `read_source` 按需调取单个 chunk（有界截断），不入活跃视图常驻。
- 与「合并抽取 / 现实事件进层」（unified-extract-events 原 D1-D6，已搁置）路线二选一——本路线不动抽取、风险更低。

### D2: document_chunks 加 content 列（原文存储）

`document_chunks` 表加 `content TEXT` 列（存原文 chunk 文本，`NULL` 向后兼容旧库）：

- 新建库：`auxiliary_tables` 的 CREATE 已含 `content`。
- 旧库：`IF NOT EXISTS` 不加列，由 `_migrate_content_column` 检测 + `ALTER TABLE` 补（D4）。
- 写入时机：`IdempotencyCheckPlugin.record_ingested` 把 chunk text 连同 hash 写入 `content`（mark-on-success，与 hash 同写、同事务——出错/中断未落盘的块不写、续跑重试）。

### D3: read_source 工具（载重边界）

agent 新工具 `read_source(node_id)`（`readonly=True`）：

- 读节点 `extensions.source_tracking.sources[].chunk_id` → 查 `document_chunks.content` → 返回该 chunk 原文。
- 多 source 去重（`(doc_id, chunk_id)` 集合）；单 chunk 超 1500 字截断（保 agent 上下文有界）。
- 原文未存（旧库 content=NULL）/ 非 SQLite 存储 / 节点无来源记录 → 降级告知，不抛异常。

**载重不破**：原文走 `document_chunks`（source 存储表）**非事件节点**——载重命根禁的是「核心反查同 universe 事件」，原文 chunk 是 source 存储且查询走独立表不经事件节点。`read_source` 是工具结果进 agent `context_budget`（由会话折叠 / 预算管），**不入图节点活跃视图**（T 不变量针对图节点活跃视图，工具结果不参与守门估算）。

### D4: 旧库迁移（_migrate_content_column）

`SourceTrackingPlugin.initialize` 调 `_migrate_content_column`：检测 `document_chunks` 无 `content` 列 → `ALTER TABLE document_chunks ADD COLUMN content TEXT`（幂等，已有列不重复加）。失败仅告警——回溯降级「原文未存」（旧库需重建图才记原文）。

### D5: locomo 接入 + prompt 引导

- `locomo/scripts/agent_eval.py` 的 `QUERY_TOOLS` 加 `read_source`（cat4 single-hop 直接受益）。
- `build_query_system_prompt` 引导：single-hop / 精确措辞 / 原话 / 具体细节题，检索到事实后用 `read_source` 核对原文再作答；**信息未提及 / 对抗性问题**：若 `read_source` 回溯的原文不直接支持，据实说"未提及"、不为「答点什么」硬答。
- agent 自判相关性（非每题强制调 read_source；普通作答不必）。

## 风险与权衡

- **载重**：原文走 `document_chunks` 独立表非事件节点，不破载重命根；`read_source` 工具结果进 `context_budget` 不入活跃视图。
- **旧库**：`content=NULL` 降级「原文未存」，重建图后生效（locomo / longmemeval / multihop-rag 均复用 source_tracking，重建后一并受益）。
- **成本**：`read_source` 按需（agent 判精确题才用），单次 SQLite 主键查 `(doc_id, chunk_id)`，零 LLM。
- **截断**：单 chunk 1500 字截断（agent 上下文有界）；完整 chunk 仍在 `document_chunks`（可二次查）。

## 影响面

- `memory-agent` spec：工具集加 `read_source`（默认 12 → 13）+ `read_source` 原语 requirement。
- `auto-persistence` spec：`document_chunks.content` 列 + `record_ingested` 记原文 + 旧库迁移 requirement。
- 代码（均已落地）：`source_tracking.py`（content 列 / 迁移 / record_ingested text）、`write_pipeline.py`（`_pending_source_text` 透传）、`mcs_agent/memory.py`（`_do_read_source`）、`mcs_agent/tools.py`（`read_source` ToolSpec）、`mcs_agent/loop.py`（prompt）、`bench/locomo/scripts/agent_eval.py`（QUERY_TOOLS + prompt）。
- 测试：`tests/test_source_recall.py`（存储层迁移 + 记原文）、`tests/test_agent_tools.py`（handler 转发 + readonly）。
