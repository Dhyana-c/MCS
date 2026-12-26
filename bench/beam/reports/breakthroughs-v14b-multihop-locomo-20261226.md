# 三项通用能力突破与复测报告（2026-12-26）

本次工作围绕 9 项通用能力矩阵中 ROI 最高的 3 个缺口完成实现与实测（全程零新建核心图谱、零数据集特调）：

1. **工具 Schema 瘦身 + 结构化动态推理策略**（`mcs_agent/graph_tools.py`、`mcs_agent/focus.py`、`mcs_agent/answerer.py`）
2. **互补证据重排 `rerank_complementary`**（`mcs/core/ranking.py`）
3. **阶段性归纳打通**：在 `beam-100k-v8-full` 的副本上构建 `summaries(scope='checkpoint')`（原库零修改），打通 `render_checkpoints` / 扩容 `stage_ledger` / 修正 `ANSWER_SYSTEM_PROMPT` 对写时章节摘要的过度防卫，并修复并行 `recall_calls >= 10` 失控刹车。

> 标注说明：所有对比均采用**同批盲评**口径；跨批次判分存在显着波动（下文明确单列）。

---

## 一、改动与体积测量

| 项目 | 文件 | 结果 |
|---|---|---|
| 工具 Schema 瘦身（`FOCUS_CONTROL_PROPS` 仅在 `search` 暴露，`QueryState.execute` 仍兼容剥离；精简工具描述） | [graph_tools.py](file:///d:/code/mcs/mcs_agent/graph_tools.py)、[focus.py](file:///d:/code/mcs/mcs_agent/focus.py) | `BASE`: `3,005 → 2,714` chars（`-9.7%`）；`FOCUS`: **`4,659 → 3,405` chars（`-26.9%` / 每轮）** |
| 动态推理策略 `needs_reasoning()`（纯结构信号：多阶段/多源/待办/多结论/冲突） | [answerer.py](file:///d:/code/mcs/mcs_agent/answerer.py) | 新增单测覆盖；排除常驻 checkpoint 后 BEAM 60 题触发率 `76.7%` |
| 互补证据重排 `rerank_complementary()`（BM25 + IDF 未覆盖查询词增益 − Jaccard 冗余惩罚） | [ranking.py](file:///d:/code/mcs/mcs/core/ranking.py) | 新增单测 `tests/test_ranking_complementary.py` |
| `catalog` 展示最多 6 条 checkpoint（预览 160 字） | [catalog.py](file:///d:/code/mcs/mcs/core/catalog.py) | 无破坏性变更 |
| `render_checkpoints()` + 扩容 `stage_ledger`（`finalizing` 下 `4,800` chars / 单阶段 `360` chars）+ `recall_calls >= 10` 刹车 | [focus.py](file:///d:/code/mcs/mcs_agent/focus.py) | `doc <= 8` 时 `finalizing` 覆盖全阶段（`max_chars=11,000`），搜索中间轮仅传标签索引（`<=1,400` chars） |
| 校准 `derived_checkpoints` 证据语义（与搜索预览区分） | [answerer.py](file:///d:/code/mcs/mcs_agent/answerer.py)、[focus.py](file:///d:/code/mcs/mcs_agent/focus.py) | `originals` 仍为冲突/数字/归因最高权威，不再将写时全量章节摘要当成“未验证传闻”对冲掉 |

---

## 二、MultiHop-RAG 离线互补重排（2,255 道有效题，0 LLM Token）

数据源：`bench/multihop_rag/outputs/full-official-v3-20261220/results/`（排除 `null_query` 及聚合列表文件后 2,255 题）。

| 方案 | Hit@10 | Hit@4 | MRR@10 | MAP@10 | All@10 |
|---|---:|---:|---:|---:|---:|
| 基线 `retrieval_list` | 94.81% | 89.58% | 67.45% | 36.39% | 38.63% (871/2255) |
| 基线 `full_chunks` | 93.04% | 80.84% | 61.38% | 31.63% | 33.30% (751/2255) |
| 基线 `graph_source_blocks` | 78.89% | 61.86% | 46.71% | 21.60% | 18.27% (412/2255) |
| 纯 BM25 仅重排原 `retrieval_list` | 94.72% | 90.38% | 74.47% | 39.82% | 38.89% (877/2255) |
| **`COMP retrieval_list`（`cw=0.60, rp=0.35`，同集合零补位）** | **94.90%** | **90.86%** | **74.74% (+7.29pp)** | **40.67% (+4.28pp)** | 39.02% (880/2255) |
| `TIERED ret+fch+gsb`（`cw=0.00, rp=0.00`） | 97.21% | 90.95% | 74.56% | 40.67% | 45.10% (1017/2255) |
| **`TIERED ret+fch+gsb`（`cw=0.60, rp=0.35`）** | **97.25% (+2.44pp)** | **91.31% (+1.73pp)** | **74.48% (+7.03pp)** | **41.16% (+4.77pp)** | **44.97% (1014/2255, +143 题)** |

按题型拆解（`BASE retrieval_list → TIERED ret+fch+gsb cw=0.60 rp=0.35`）：

| 题型 | 题数 | Hit@10 | MRR@10 | MAP@10 | All@10 |
|---|---:|---:|---:|---:|---:|
| `comparison_query` | 856 | 94.98% → **96.85%** | 67.14% → **74.70%** | 41.58% → **47.02%** | 55.96% → **62.73%** |
| `inference_query` | 816 | 93.14% → **97.55%** | 70.95% → **77.63%** | 31.05% → **35.81%** | 17.16% → **25.74%** |
| `temporal_query` | 583 | 96.91% → **97.43%** | 62.99% → **69.75%** | 36.24% → **40.07%** | 43.22% → **45.80%** |

> 说明：公开榜 Lumimax 参考值为 `Hit@10=92.95%`、`MRR@10=74.25%`（口径与模型版本不完全等同）。`TIERED` 仅复用 `v3` 同次查询已落盘的 `full_chunks` 与 `graph_source_blocks` 补足空位，无新增检索或 LLM 调用；即便完全不补位，`COMP retrieval_list` 也已将 `MRR@10` 推至 `74.74%`。

---

## 三、LoCoMo `v16`（5 组留出对话，100 题，零重建，4 路同批盲评）

| 系统 | 正确 | 部分 | 错误 | 准确率 | 官方 F1 | 题均 Token | 题均耗时 | `TooLarge` | 证据召回 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`v16`** | **84** | 5 | **11** | **84.0%** | **0.4198** | **51,736** | 16.19s | 0 | 76.94% |
| `v15` | 84 | 4 | 12 | 84.0% | 0.3544 | 53,312 | 15.68s | 0 | 78.03% |
| `v13` | 86 | 3 | 11 | 86.0% | 0.3823 | 56,647 | 16.32s | 0 | 79.61% |
| `fc_1017` | 83 | 4 | 13 | 83.0% | 0.5628 | 29,693 | 2.75s | — | — |

- 题均 Token 较 `v15` 降 `-3.0%`（`-1,576`），较 `v12`（`67,194`）累计降 **`-23.0%`**；官方 F1 较 `v15` 回升 **`+6.54pp`**（`Cat1: 14→15`，`Cat4: 20→19`，`Cat2/3/5: 20/10/20` 持平）。
- `v16` 省下的 Token 小于纯 Schema 瘦身理论值（约 `~3K`），因 LoCoMo 库内已建 `141` 条 `checkpoint`，`derived_checkpoints` 额外占用了约 `~1.4K` Token/题。

---

## 四、BEAM 100K：`checkpoint` 构建与 `summarization` 根因修复

### 1. 副本 `checkpoint` 构建成本（原 `v8-full` 未修改）

位置：`bench/beam/outputs/beam-100k-v14-checkpoints/`（`chunk_batch_chars=24000, max_span_chars=80000`，`DeepSeek-V4.1-Flash-1017`，`thinking=disabled`）。

| 对话 | 文档数 | 批次 | 生成 checkpoints | 总字符 | 耗时 |
|---|---:|---:|---:|---:|---:|
| `idx0` | 3 | 23 | 23 | 24,411 | 92.6s |
| `idx15` | 5 | 30 | 30 | 22,680 | 98.6s |
| `idx17` | 5 | 35 | 35 | 26,163 | 119.3s |
| **合计** | 13 | 88 | **88** | 73,254 | **580,628 tok** |

### 2. `v14` 诊断发现（为何初版 `summarization` 仅 `0.23~0.32`）

1. **阈值截断**：`v14` 设了 `len(enriched) <= 24`，导致 `idx15`（30）和 `idx17`（35）只展示 `6/30`、`6/35` 个 checkpoint。
2. **过度防卫反噬**：`v14_on` 已经看到了 5 阶段计划、安全加固、Confluence 文档、面试准备等内容，却按旧提示词将其全部标成“derived only / 未验证”对冲掉——官方 Nugget 裁判对“hedged without committing”直接判 `0`，且**开启推理反而更听话**（`idx0 q-16` 从 `v14_off=0.60` 跌至 `v14_on=0.20`）。

### 3. 修复后 `v14b` `global12` 同批盲评（官方 Nugget / Kendall Tau-b，`errors=0`）

| 系统 | `global12` 总分 | `event_ordering` (6) | `summarization` (6) | 题均搜索 Token | `recall` 调用 |
|---|---:|---:|---:|---:|---:|
| `fc_think_on` | **0.5524** | 0.4380 (`r=0.447 / τ=0.803`) | 0.6667 | ~142K FC | — |
| `v14_on`（修复前） | 0.3549 | 0.4872 (`r=0.508 / τ=0.788`) | 0.2226 | 81,349 | 152 |
| `v13_on`（无 checkpoint） | 0.4518 | **0.5583** (`r=0.558 / τ=0.833`) | 0.3452 | 75,854 | 151 |
| **`v14b_off`（关推理）** | 0.5405 | 0.3408 (`r=0.350 / τ=0.803`) | **0.7400 (+51.7pp vs `v14_on`, +7.3pp vs FC)** | **72,027** | **99** |
| **`v14b_on`（开推理）** | **0.5463** | **0.5164 (+7.8pp vs FC)** | **0.5762 (+35.4pp vs `v14_on`)** | **72,027** | **99** |

- 题均搜索 Token 较 `v11`（`92,037`）降 **`-21.7%`**，较 `v14`（`81,349`）降 **`-11.5%`**；`recall` 调用较 `v12`（`274`）降 **`-63.9%`**。

---

## 五、BEAM 100K 全量 60 题 `v14b` 同批盲评（官方 Nugget / Tau-b，`errors=0`）

| 系统 | **60 题总分** | `idx0 / idx15 / idx17` | `sum` | `EO` | `abs` | `IE` | `TR` | `MSR` | `CR` | `IF` | `KU` | `PF` | **题均总 Token** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`v14b_on`** | **0.7002** | **0.6942 / 0.7732 / 0.6333** | **0.6691** | 0.2500 | 0.5000 | **1.0000** | **0.8333** | 0.7083 | 0.7083 | 0.7500 | 0.8333 | **0.7500** | **76,796**（65.5K+11.3K） |
| `v14b_dyn` | 0.6919 | — | — | — | — | — | — | — | — | — | — | — | **76,656** |
| **`v14b_off`** | **0.6793** | 0.6817 / 0.7411 / 0.6150 | **0.6119** | 0.2639 | 0.5000 | **1.0000** | 0.7500 | 0.7083 | 0.6250 | 0.7500 | 0.8333 | **0.7500** | **75,365**（65.5K+9.9K） |
| `expd_think_on` | 0.6827 | 0.6342 / **0.7982** / 0.6158 | 0.3691 | 0.2500 | 0.3333 | **1.0000** | **0.8333** | **0.9583** | **0.7500** | 0.7500 | 0.8333 | **0.7500** | ~92K |
| `fc_v1` | 0.6622 | 0.6125 / 0.7232 / **0.6508** | 0.5941 | **0.2778** | **0.6667** | 0.7500 | 0.5000 | 0.7083 | 0.7083 | 0.7500 | **1.0000** | 0.6667 | 142,099 |
| `mcs_v9_l2` | 0.6531 | 0.6592 / 0.7744 / 0.5258 | 0.3369 | 0.2777 | 0.5000 | 0.9167 | 0.6667 | 0.7917 | 0.7083 | **0.8333** | 0.8333 | 0.6667 | 84,016 |

核心结论：
- **`v14b_on`（70.02%）同批盲评第一**：超越 `fc_v1` **`+3.80pp`**（总 Token **`-46.0%`**，题均 `76.8K` vs `142.1K`），超越 `mcs_v9_l2` **`+4.71pp`**，超越 `expd_think_on` **`+1.75pp`**。即便完全关推理的 **`v14b_off`（67.93%）** 也高于 `fc_v1`（`66.22%`）。
- **`summarization` 大幅跃升**：`mcs_v9_l2 33.69%` → `expd_think_on 36.91%` → **`v14b_on 66.91%`**（反超 `fc_v1 59.41%` **`+7.50pp`**）。
- **`abstention` 无回退**：`50.0%`（高于 `expd_think_on` 的 `33.3%`，持平 `mcs_v9_l2` 的 `50.0%`）。
- **搜索工具分布显著收敛**：`read_source=590`, `search=443`, `recall=112`, `restore=17`, `associate=16`, `timeline=12`（题均搜索 Token 从 `v9` 的 `84,016` 降至 **`65,481`，`-22.1%`**）。

---

## 六、局限性与下一步

1. **裁判方差**：同一份 `fc_think_on` 在两次 `global12` 判分中分别为 `0.6742` 与 `0.5524`（`summarization 0.9345 → 0.6667`）；`event_ordering` 在 `global12` 中 `v14b_on=0.5164`，在 60 题全批中所有系统均落在 `0.25~0.28`（`idx0 q-05`、`idx15 q-04` 全部为 `0.0`）。必须坚持同批盲评并继续关注 `event_ordering` 确定性判定。
2. **`associate` 使用偏少与 `MSR` 波动**：`v14b` 60 题 `associate` 仅调用 `16` 次（`0.27/题`），`multi_session_reasoning` 从 `expd_think_on 95.8%` 降至 `70.8%`（6 题样本，约 1.5 题差距），值得单独排查。
3. **冲刺 BEAM 100K 78%+ 与扩展性验证**：优先补 `event_ordering` 的来源时序锚定 + 排查 `MSR` 退化，随后在本地已有的 `500K` / `1M` parquet 上验证长上下文优势与 Token 曲线。

## 七、原始输出位置（gitignored）

- MultiHop-RAG 离线重排脚本：`eval_multihop_complementary.py` / `eval_multihop_tiered.py`（会话 `scratch/`）
- LoCoMo `v16`：`bench/locomo/outputs/heldout-v16-schema-summary.json`
- BEAM `v14` 副本：`bench/beam/outputs/beam-100k-v14-checkpoints/`
- BEAM `v14` / `v14b` `global12`：`bench/beam/outputs/beam-100k-v14-global12/`、`beam-100k-v14b-global12/`
- BEAM `v14b` 60 题全量：`bench/beam/outputs/beam-100k-v14b-full60/summary.json`
