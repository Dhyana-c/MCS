# LoCoMo 官方全量 1,540 题（`v0.3.0` + `state_nothink`）评测报告

2026-12-28 · 10/10 组对话 · 1,540/1,540 道非对抗题 · `mcs-core 0.3.0`（tag `V0.3.0` / commit `6ce2bc3`）

## 结论

在**全部 10 组对话、官方全部 1,540 道非对抗题（category 1–4）**上，使用冻结版 `mcs-core 0.3.0`（默认提示词 + `--metacognition-mode state` + `--answer-format default` + 关闭推理）完成端到端建图与评测，`vector_errors = 0`，零报错：

- **`mcs-strict`（严判三档，只计 `CORRECT`）**：**`84.35%`（`1,299 / 1,540`）**（另 `114` `PARTIAL`、`127` `WRONG`）。
- **`mem0_prompt`（同批原始回答双判，二档）**：**`90.19%`（`1,389 / 1,540`）**（`151` `WRONG`）。
- **泛化表现一致（新旧两组零过拟合）**：本次首次新建的 5 组对话（`conv-26/41/43/44/47`，`755` 题）在两套裁判上分别为 **`84.64%` / `90.46%`**，略高于复用既有图库的 5 组（`conv-30/42/48/49/50`，`785` 题：`84.08%` / `89.94%`）。
- **证据召回与成本**：`1,536` 道有标注题的微平均证据召回率达 **`89.81%`**，其中 **`1,295 / 1,536`（`84.31%`）**找齐全部标注证据；单题平均消耗 **`44,063` token**（总计 `67,857,686` token），远低于此前 100 题开发试点的 `50.5K/题`。

## 方法与可复现条件

- **建图**：
  - 既有 5 组复用只读母库副本：`heldout-conv-{30,42,48,49,50}-v16-schema-qa20/graph.db`（源自 `v12-full`）。
  - 缺失 5 组本轮新建：`heldout-conv-{26,41,43,44,47}-v030-full/graph.db`（`turn_agent_ingest.py --window-turns 5 --prev-window 2 --max-steps 7 --auto-split --maintain-rounds 2 --summarize-hubs --checkpoints`，合计消耗 **`10,661,083` token**，`vector_errors = 0`）。
  - 全部 10 组均包含 `frames`、`catalog`、`hub` 摘要与 `checkpoint` 摘要；未建 `rules`（LoCoMo 不含前瞻性指令遵循题）。
- **查询**：`DeepSeek-V4.1-Flash-1017`（关闭推理，`temperature = 0.0`），本地 `BGE-M3`，`--metacognition-mode state`，`--answer-format default`，`--answer-thinking disabled`，`--exclude-adversarial --count 500 --turn-lines`；`1,228` 题 `finalized`、`312` 题 `implicit`。
- **双裁判（同批原始 `raw_reply`，均启用 `--all-non-adversarial` 校验完整题号集合）**：
  - `mcs-strict`：`judge_eval.py` 默认严格三档模板（`759,786` token）。
  - `mem0_prompt`：外部二档 `ACCURACY_PROMPT` 模板（`1,072,340` token）。
- **与公开榜单口径差异提醒**：两套裁判均使用 `DeepSeek-V4.1-Flash-1017`（与回答模型同系，`temperature = 0.0`），**不等价于**外部项目（如 Mem0 `92.5%`、ContextStream `95.7%` 等）使用的 `gpt-4o-mini` / `Claude` 裁判与回答模型组合，不能直接相减排座次。

## 分类别结果（`n = 1,540`）

| 题型 | 题数 | `mcs-strict` 正确率 | `CORRECT / PARTIAL / WRONG` | `mem0_prompt` 正确率 | `CORRECT / WRONG` |
|---|---:|---:|---:|---:|---:|
| `cat=1` 多跳（Multi-hop） | 282 | 67.73% | 191 / 69 / 22 | **85.46%** | 241 / 41 |
| `cat=2` 时间（Temporal） | 321 | 82.87% | 266 / 24 / 31 | **90.65%** | 291 / 30 |
| `cat=3` 开放推理（Open-domain） | 96 | 52.08% | 50 / 8 / 38 | 56.25% | 54 / 42 |
| `cat=4` 单跳（Single-hop） | 841 | **94.17%** | 792 / 13 / 36 | **95.48%** | 803 / 38 |
| **合计（非对抗全量）** | **1,540** | **84.35%** | **1,299 / 114 / 127** | **90.19%** | **1,389 / 151** |

注：`cat=1` 多跳在 `mcs-strict` 下有 `69` 题判 `PARTIAL`（多因多要点答案缺一或保守表述），在二档 `mem0_prompt` 下大多计入 `CORRECT`（`67.73% → 85.46%`）；`cat=3` 开放推理（`52.08% / 56.25%`）是当前最明确的短板。

## 分会话明细与新旧对照

| 分组 / 会话 | 来源 | 题数 | 题均 Token | 原始 F1 | `mcs-strict` | `mem0_prompt` |
|---|---|---:|---:|---:|---:|---:|
| `conv-26` | 新建 | 152 | 44,001 | 11.81% | 87.50%（133） | 94.08%（143） |
| `conv-41` | 新建 | 152 | 44,710 | 11.19% | 90.79%（138） | 96.05%（146） |
| `conv-43` | 新建 | 178 | 41,048 | 10.20% | 79.78%（142） | 85.96%（153） |
| `conv-44` | 新建 | 123 | 45,727 | 12.35% | 83.74%（103） | 88.62%（109） |
| `conv-47` | 新建 | 150 | 37,056 | 9.71% | 82.00%（123） | 88.00%（132） |
| **新建 5 组合计** | — | **755** | — | — | **84.64%（639/755）** | **90.46%（683/755）** |
| `conv-30` | 既有 | 81 | 44,040 | 8.82% | 92.59%（75） | 96.30%（78） |
| `conv-42` | 既有 | 199 | 46,134 | 9.05% | 80.40%（160） | 88.94%（177） |
| `conv-48` | 既有 | 191 | 44,685 | 10.10% | 86.39%（165） | 90.05%（172） |
| `conv-49` | 既有 | 156 | 47,062 | 10.51% | 80.77%（126） | 89.10%（139） |
| `conv-50` | 既有 | 158 | 45,948 | 9.69% | 84.81%（134） | 88.61%（140） |
| **既有 5 组合计** | — | **785** | — | — | **84.08%（660/785）** | **89.94%（706/785）** |

## 效率、工具统计与已知边界

- **工具总调用**（`1,540` 题，均 `12.44` 次/题）：`read_source = 9,371`（`6.09/题`）、`search = 8,011`（`5.20/题`）、`associate = 1,076`（`0.70/题`）、`timeline = 301`（`0.20/题`）、`restore = 291`（`0.19/题`）、`recall = 79`（`0.05/题`）、`events_for = 36`（`0.02/题`）。
- **读取覆盖与去重**：`reads = 8,624`（`new_reads = 4,504`、`earlier_turn_dup = 3,988`、`dup_only_read_turns = 2,676`）；`cache_hit = 3,313`、`overlap_dedup = 982`、`duplicate_evidence = 979`；`focus = 67`、`conclude = 55`。重复回读占比仍有进一步压缩空间。
- **原始 F1 为 `10.33%` 的原因**：本轮采用 `--answer-format default` 输出带原文引证、日期与限定条件的完整自然语言回答，未经短答案格式抽取，因此词级 F1 不能反映语义正确率。
- **总成本**：新建 5 组 `10,661,083` + 全量 `1,540` 题 QA `67,857,686` + 双裁判 `1,832,126` = **`80,350,895` token**。

## 复现与产物

- 本地完整原始产物位于 `bench/locomo/outputs/full-official-v030-state-1540-20261228/`（含 `qa/`、`judge_mcs_strict/`、`judge_mem0_prompt/`、`summary.json`），新建图库位于 `bench/locomo/outputs/heldout-conv-{26,41,43,44,47}-v030-full/graph.db`。
- 关键命令：
  ```powershell
  python -X utf8 -u -m bench.locomo.turn_agent_ingest OUT --sample conv-26 `
    --window-turns 5 --prev-window 2 --max-steps 7 --model DeepSeek-V4.1-Flash-1017 `
    --base-url https://www.moyu.cn/v1 --window 50000 --cap 6000000 `
    --auto-split --maintain-rounds 2 --summarize-hubs --checkpoints

  python -X utf8 -u -m bench.locomo.eval_existing_graph QA_OUT --source-db DB `
    --sample conv-26 --count 500 --seed 42 --exclude-adversarial --turn-lines `
    --temperature 0.0 --metacognition-mode state --answer-format default `
    --answer-thinking disabled --workers 10 --cap 25000000 --resume
  ```
