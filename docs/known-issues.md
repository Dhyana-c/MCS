# 已知问题

[文档索引](INDEX.md) · [迁移与兼容边界](migration.md) · [评测与能力边界](evaluation.md)

> 本页仅记录当前代码中**仍未修复的开放问题**与评测边界；此前发现的 `mcs-agent`/`mcs-mcp` 严格预算阻塞、`MCSBuilder` 缺省 `read_llm` 误报、`migrate --provider openai`、`AgentBuilder` 覆盖 `token_budget`、`migrate.py` 超长分块/续跑/WAL 问题、CLI 旧库早拒绝遗漏和 `__version__` 漂移均已修复并补齐单测。

## 服务与配置

### 1. `create_mcs` / `create_agent` 无参默认仍为严格预算

- `RequestBudget` 默认 `strict=True, counter=None`。这是刻意的防越界安全契约，编程式调用未传 `budget` / `counter` 时会在首次 LLM 调用报 `BudgetError`。
- 命令行服务已提供显式开关：`mcs-agent` 设置 `MCS_ALLOW_ESTIMATE=1`，`mcs-mcp` 传 `--allow-estimate` 或设 `MCS_ALLOW_ESTIMATE=1`，CLI `python -m mcs` 传 `--allow-estimate`。

### 2. `AgentConfig.from_file()` 不展开 `${VAR}`

- 与 `MCSConfig.from_file()` 不同，[`mcs_agent/builder.py`](../mcs_agent/builder.py) 的 `AgentConfig.from_file()` 目前不做 `${VAR}` 环境变量插值，因此密钥建议从环境注入。

### 3. 图谱根节点只列出现实世界的实体

- `Graph.graph_view("__seed_root__")` 只查询 `universe='__reality__'` 的实体，纯虚构/作品世界库在默认根节点下会返回空列表。

### 跨文档同名实体可能被拆开

在 PyPI 0.2.1 的中英文真实模型快速开始中，模型分别将两处张三和两处 Alice 识别为不同的实体。仅凭同名无法确认身份。若材料允许，提供有区分度且不敏感的标识，并通过原文核实。不要把借调通知中的历史状态直接当作当前岗位。离线示例使用预设抽取和回答，无法反映这一风险。

## 批量导入与文档生命周期

### 4. `bulk.py` 不支持多 `universe` 与文档更新/删除

- [`mcs/core/bulk.py`](../mcs/core/bulk.py) 目前硬编码 `universe=REALITY` 与 `version=None`，批量接口暂不支持作品世界和文档新版本。
- 原生图支持传新 `version` 共存写入，但**不会自动下线旧版本产生的事实/事件**，且 `Graph` 没有公开的文档级 `delete` / `retract` 接口。
- `migrate.py` 的 `--total` 仍按 `Graph.ingest` 单块独立作用域计算，暂未作全迁移累计总额度硬上限；跳过项仍记入 `completed`，如需重试需使用新的 checkpoint 目录。

## 代码分层与文档一致性

- **历史规范**：`openspec/` 下大量规范仍对应已退役的插件时代实现，需在后续单独清理或归档。

## 评测与能力边界

- **引擎统一后待复测**：[评测与能力边界](evaluation.md) 中的 MultiHop-RAG 成绩（`focus609.md`）记录于 `47c2169` 之前，需在当前统一内核上复测确认。
- **缺少无图强基线对照**：目前尚无同模型、同预算下 `BM25 + 向量 + 原文回读 Agent` 对原生 `Graph` 的严格同台对照。
- **图质量待项**：`focus609` 诊断显示 609 篇全库仍有 5,898 条 `pending` 待查事实、2,673 个同空间重名多 ID 实体待区分，且 169 道有答案题中仅 76 题标准证据能经共享实体连通。
- **对话记忆基准偏弱**：历史 LoCoMo 评测报告（[`bench/locomo/outputs/agent_run/REPORT.md`](../bench/locomo/outputs/agent_run/REPORT.md)）排除 adversarial 后正确率为 44.2%，需完成失败归因与复测。
