# 已知问题

[文档索引](INDEX.md) · [迁移与兼容边界](migration.md) · [评测与能力边界](evaluation.md) · [排障手册](troubleshooting.md)

> 本页记录当前 `0.3.0` 之后**仍未修复的开放问题**、**实验/预览状态功能**与评测边界；此前发现的 `mcs-agent`/`mcs-mcp` 严格预算阻塞、`AgentConfig.from_file()` 不展开 `${VAR}`、`mcs-mcp` 未知参数静默忽略、`/chat` 异常无映射、LLM 预算模式下无瞬时重试、`MCSBuilder` 缺省 `read_llm` 误报、`migrate` 相关问题与 `__version__` 漂移均已修复并补齐单测。

## 功能成熟度与验证状态

以下能力已完成不同程度的验证，注意各自边界：

- **已大量投入评测（不再标“实验性质”）**：原生 `Graph` 焦点检索循环、`state` 元认知与互补重排、派生记忆层（目录、`FrameStack`、`final` 检查点、热点摘要、用户规则）、方向性压缩（`auto_split` / `maintain` / `repartition`，已在全量 LoCoMo、BEAM `100K/500K` 与 609 篇压测中使用）、`mcs revisions` 人工审批 CLI（单测与 BEAM `100K` 副本库表级核验通过）。
- **预览阶段（Preview）**：**宿主驱动无密钥 MCP 模式（`mcs-mcp --host-native`、`--allow-learn`、`--allow-revise`、`mcs install-host`、`mcs-memory` Skill）**——已完成单测与子进程 stdio 离线测试，**尚未**完成 Claude Code / Codex 真机交互验收（Codex 未在验证机安装）。
- **实验性质（Experimental）**：**自动原文复核修正（`auto_revise` / `Revisions.review`）**——默认关闭；小样本故障注入与撤销已测，自然问答收益与误判率尚未在大规模语料证明（BEAM `100K` 副本试跑仅命中极少数题目，尚无超过单轮波动的净收益）。
- **可选 / 实验**：可选一跳向量（`--vectors` / `[local]`）与 `generalize`（默认未接入 Agent/MCP 工具表）。
- **Web UI（`mcs serve`）**：无认证，仅限本机演示与调试（绑定非 localhost 地址时会输出警告）。
- **多 `universe` / 跨 `universe`**：**未实现**（非实验功能）；项目隔离一律靠独立 `--db` 文件。

## 服务与配置

### 1. `create_mcs` / `create_agent` 无参默认仍为严格预算

- `RequestBudget` 默认 `strict=True, counter=None`。这是刻意的防越界安全契约，编程式调用未传 `budget` / `counter` 时会在首次 LLM 调用报 `BudgetError`。
- 命令行服务已提供显式开关：`mcs-agent` 设置 `MCS_ALLOW_ESTIMATE=1`，`mcs-mcp` 传 `--allow-estimate` 或设 `MCS_ALLOW_ESTIMATE=1`，CLI `python -m mcs` 传 `--allow-estimate`。

### 2. 跨文档同名实体可能被拆开

在真实模型快速开始中，仅凭同名无法确认身份时，模型可能将两处同名人物识别为不同实体。若材料允许，提供有区分度且不敏感的标识，并通过原文核实。不要把借调通知中的历史状态直接当作当前岗位。离线示例使用预设抽取和回答，无法反映这一风险。

### 3. SQLite 默认仍为 rollback journal 模式

- `Store` 读写连接设置 `PRAGMA foreign_keys=ON` 与 `timeout=10`，但未强制启用 `WAL`（以兼容只读容器或无 `-shm` 写权限挂载）。如多进程同时读写同一图库遇到锁冲突，详见[排障手册](troubleshooting.md)。

## 批量导入与文档生命周期

### 4. `bulk.py` 不支持文档新版本与撤销/删除

- [`mcs/core/bulk.py`](../mcs/core/bulk.py) 目前硬编码 `version=None`（底层 `universe` 字段仅作默认 `__reality__` 占位，多 universe 功能当前未实现），批量接口暂不支持文档新版本。
- 原生图支持传新 `version` 共存写入，但**不会自动下线旧版本产生的事实/事件**，且 `Graph` 没有公开的文档级 `delete` / `retract` 接口。
- `migrate.py` 的 `--total` 仍按 `Graph.ingest` 单块独立作用域计算，暂未作全迁移累计总额度硬上限；跳过项仍记入 `completed`，如需重试需使用新的 checkpoint 目录。

### 5. 无版本文档的分段读取没有溯源区间

- 直接按块写入（未登记 `originals`）的文档仍可用 `build_catalog` 建目录，但 `read_source("seg:…")` 对这类文档不记录可校验的溯源区间，因为文档坐标没有不可变的原文可供核对。这类读取不能映射回原文坐标作为引用依据（`restore` 仍可查看）；需要可引用的回读时用块或文档范围。

## 评测与能力边界

- **三套冻结评测已完成（`v0.3.0`）**：MultiHop-RAG `2,556` 题（[报告](../bench/multihop_rag/reports/full_v030_state_20261228.md)）、LoCoMo `1,986` 题（[报告](../bench/locomo/reports/full-official-v030-state-1540-20261228.md)）、BEAM `100K/500K` `1,100` 题（[报告](../bench/beam/reports/beam-100k-500k-20261229.md)）。模块归因与工具统计见[工具影响分析](../bench/reports/tool-impact-v030.md)和[模块贡献归因](../bench/reports/component-attribution-20261229.md)。
- **仍缺无图强基线与纯图遍历消融**：尚无同模型、同预算下 `Text-only / Hybrid 向量 Agent` 对原生 `Graph` 及 `associate` 开关的严格同台对照；也尚未补做 `BEAM 1M/10M` 全量评测与压缩开关的独立在线消融。
- **事件排序仍是明显短板**：BEAM `500K` 的时间推理约 `72.62%`，完整事件排序 `ordering` 辅助指标仅 `8.54%`（`100K` 为 `10.04%`）。
- **同源裁判偏置风险**：LoCoMo 与 BEAM 的语义裁判均使用 `DeepSeek-V4.1-Flash-1017`（与回答模型同源），尚缺异构模型复判或人工抽查校准。
- **图质量待项**：`focus609` 诊断显示 609 篇全库仍有 5,898 条 `pending` 待查事实、2,673 个同空间重名多 ID 实体待区分。
