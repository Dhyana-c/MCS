## Why

LoCoMo conv-26 诊断（2026-07-24，配合收尾轮 bug 修复后 v9=57.7%）实证：**single-hop（cat4，70/194 = 36% 题量）正确率仅 44%，是 overall 冲 80% 的最大拖累**。深挖失分 case（cat4-3）定位到**结构性根因**，非 prompt 微调可解：

- 原文精确表述（gold「Jessica thinks Sarah is doing something amazing / will be an awesome mom」）**已在图里**——存在摄入事件节点 content（会话原文 `[1:14 pm 25 May] Jessica: ...`）。
- 但 `extract_concepts` 把它**归纳成 lean 事实**（`Jessica wishes Sarah the best on her adoption journey`，~24 token / 100 字符）——丢 gold 措辞。lean 是**核心不变量要求**（content ≤ ~24 token 才能活跃视图 ≤ T）。
- agent 检索到归纳事实（"wishes the best"），**不回溯原文**（载重命根 + toolset 锁单 universe）→ 答不准。

**三条死路**（均已实证排除）：
1. **多次抽取 / self-consistency**：每次 `extract_concepts` 都压成 lean 归纳，多次采样仍泛化——是**精度问题非召回问题**。
2. **放宽 fact content lean**：直接冲击核心不变量（活跃视图 ≤ T）。
3. **靠事件节点原文**：载重命根禁止核心反查同 universe 事件（防事件漏回核心撑爆活跃视图）。

**解法 = 原文按需回溯**：agent 检索到归纳事实后，经 `source_tracking` 回溯来源 chunk **原文**拿精确措辞。事实仍 lean（不变量不破），原文不入活跃视图常驻、按需调取（有界）。这是 MCS 已有 `source_tracking` 基础上的自然延伸。

**缺口**：`document_chunks` 表（`source_tracking.py:178`）**只存 `content_hash`，不存原文文本**——回溯无原文可查。本 change 首要补此。

## What Changes

- **`document_chunks` 加 `content` 列**（存原文 chunk 文本，`TEXT NULL` 向后兼容旧库）。
- **ingest 时记原文**：`IdempotencyCheckPlugin.record_ingested` 把 chunk text 连同 hash 写入 `document_chunks.content`（mark-on-success 时机，与 hash 同写、同事务）。
- **agent 新工具 `read_source(node_id)`**：输入事实/概念节点 id → 读其 `extensions.source_tracking.sources[].chunk_id` → 查 `document_chunks.content` → 返回该 chunk 原文（多 source 去重、超长截断有界）。
- **agent prompt 引导**：single-hop / 精确措辞类题，检索到事实后用 `read_source` 核对原文再作答（非每题强制，agent 自判相关性）。
- **locomo `QUERY_TOOLS` 加 `read_source`**：cat4 single-hop 直接受益。

## Capabilities

### New Capabilities
- `agent-source-recall`：记忆 agent 原文回溯——从归纳事实节点按需取回来源 chunk 原文，绕开 lean 归纳丢精度，不冲击核心不变量。

### Modified Capabilities
- `memory-agent`（spec）：工具集加 `read_source`。
- `source_tracking`（plugin）：`document_chunks` 加 `content` 列 + ingest 时记原文。

## Impact

- **不变量不破**：事实节点 content 仍 lean；原文存 `document_chunks`（独立表），仅 `read_source` 按需调取单个 chunk（有界截断），不入活跃视图常驻。不违反载重命根——载重禁的是「核心反查同 universe 事件」，原文 chunk 是 **source 存储**非事件，且查询走独立表不经事件节点。
- **single-hop 精度预期 +10~20pt**（cat4 44→55-65），overall +4~7pt；多 hop / open 也受益（精确措辞核对）。
- **成本**：`read_source` 按需（agent 判精确题才用），非每题；单次 SQLite 主键查（doc_id, chunk_id），零 LLM。
- **schema 迁移**：`document_chunks` 加列，旧库 `content=NULL`（回溯降级「原文未存」）；重建图后生效。locomo / longmemeval / multihop-rag 均复用 source_tracking，一并受益。
- **载重边界澄清**：本 change 明确「原文回溯走 `document_chunks`（source 存储）而非事件节点」——不破载重，且为 Phase 2 更细粒度回溯（fact_id 级，`source_tracking.py:34` 注释已预留）铺路。
