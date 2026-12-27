# 已知问题

[文档索引](INDEX.md) · [迁移与兼容边界](migration.md) · [评测与能力边界](evaluation.md)

> 本页仅记录当前代码中**仍未修复的开放问题**、**实验性质功能**与评测边界；此前发现的 `mcs-agent`/`mcs-mcp` 严格预算阻塞、`MCSBuilder` 缺省 `read_llm` 误报、`migrate --provider openai`、`AgentBuilder` 覆盖 `token_budget`、`migrate.py` 超长分块/续跑/WAL 问题、CLI 旧库早拒绝遗漏和 `__version__` 漂移均已修复并补齐单测。

## 功能成熟度与实验状态

以下功能当前处于**实验性质**，尚未完成充分的真机或大规模验证：

- **宿主驱动无密钥 MCP 模式（`mcs-mcp --host-native`、`--allow-learn`、`--allow-revise`、`mcs install-host`、`mcs-memory` Skill、`mcs revisions` CLI）**：已完成单测与子进程 stdio 离线测试，**尚未**完成 Claude Code / Codex 真机交互验收（Codex 未在验证机安装）。
- **方向性压缩与事务级一跳分组（`auto_split` / `maintain` / `compact` / `repartition`）**：离线结构、路径可达性、SHA-256 与容量探针已通过（`887` / `673` 条方向，`163/4/10/4/2`、`0` 未读全），但**尚未**在压缩/分组后的图库上重跑在线多跳问答复核召回与答案影响。
- **原文复核自动修正（`auto_revise` / `Revisions.review`）**：默认关闭；仅完成了小样本故障注入与撤销测试，自然问答误判率与大规模稳定性待验。
- **可选一跳向量（`--vectors`）与 `generalize`**：`generalize` 默认未接入 Agent/MCP 工具表。
- **Web UI（`mcs serve`）**：无认证，仅限本机演示与调试。
- **多 `universe` / 跨 `universe`**：**未实现**（非实验功能）；项目隔离一律靠独立 `--db` 文件。

## 服务与配置

### 1. `create_mcs` / `create_agent` 无参默认仍为严格预算

- `RequestBudget` 默认 `strict=True, counter=None`。这是刻意的防越界安全契约，编程式调用未传 `budget` / `counter` 时会在首次 LLM 调用报 `BudgetError`。
- 命令行服务已提供显式开关：`mcs-agent` 设置 `MCS_ALLOW_ESTIMATE=1`，`mcs-mcp` 传 `--allow-estimate` 或设 `MCS_ALLOW_ESTIMATE=1`，CLI `python -m mcs` 传 `--allow-estimate`。

### 2. `AgentConfig.from_file()` 不展开 `${VAR}`

- 与 `MCSConfig.from_file()` 不同，[`mcs_agent/builder.py`](../mcs_agent/builder.py) 的 `AgentConfig.from_file()` 目前不做 `${VAR}` 环境变量插值，因此密钥建议从环境注入。

### 3. 跨文档同名实体可能被拆开

在 PyPI 0.2.1 的中英文真实模型快速开始中，模型分别将两处张三和两处 Alice 识别为不同的实体。仅凭同名无法确认身份。若材料允许，提供有区分度且不敏感的标识，并通过原文核实。不要把借调通知中的历史状态直接当作当前岗位。离线示例使用预设抽取和回答，无法反映这一风险。

## 批量导入与文档生命周期

### 4. `bulk.py` 不支持文档新版本与撤销/删除

- [`mcs/core/bulk.py`](../mcs/core/bulk.py) 目前硬编码 `version=None`（底层 `universe` 字段仅作默认 `__reality__` 占位，多 universe 功能当前未实现），批量接口暂不支持文档新版本。
- 原生图支持传新 `version` 共存写入，但**不会自动下线旧版本产生的事实/事件**，且 `Graph` 没有公开的文档级 `delete` / `retract` 接口。
- `migrate.py` 的 `--total` 仍按 `Graph.ingest` 单块独立作用域计算，暂未作全迁移累计总额度硬上限；跳过项仍记入 `completed`，如需重试需使用新的 checkpoint 目录。

## 评测与能力边界

- **独立语料与默认配置对照待补**：统一内核后的全量 MultiHop-RAG 检索评测已完成（见 [`full_v3_20261220.md`](../bench/multihop_rag/reports/full_v3_20261220.md)，2,556 题 / 2,255 道有答案题）；已有[默认提示词下的百题子集](../bench/reports/review-20261227.md)，仍缺同题默认提示与 V3 提示的全量对照、回答级核验，以及在压缩/分组后的图上重跑在线问答。
- **缺少无图强基线对照**：目前尚无同模型、同预算下 `BM25 + 向量 + 原文回读 Agent` 对原生 `Graph` 的严格同台对照。
- **图质量待项**：`focus609` 诊断显示 609 篇全库仍有 5,898 条 `pending` 待查事实、2,673 个同空间重名多 ID 实体待区分，且 169 道有答案题中仅 76 题标准证据能经共享实体连通。
- **对话记忆效果仍不稳定**。见[三套语料的配对验证](../bench/reports/review-20261227.md)。LoCoMo 五个会话各 20 题的新版任务均分为 36.19，含对抗题。BEAM 在固定搜索后两版均分相差 0.35 分。两项均不能作为全量结论。
