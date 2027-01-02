# MCS — Maximum-Context Subgraph

[English](README.md) · **简体中文** · [设计手册](docs/system-design.md) · [文档索引](docs/INDEX.md) · [全量评测](bench/multihop_rag/reports/full_v030_state_20261228.md) · [路线图](ROADMAP.md) · [安全说明](SECURITY.md)

**面向大模型的有界上下文记忆引擎：不赌无限大窗口，也不做黑盒 Top-K 切片，让模型在有限工作记忆（如 `50K`）里主动探索可持续生长的知识图谱。**

- **图是长期记忆**：实体、事实、不可变事件与原文版本坐标分离保存，存储层与检索协议解耦（当前默认内置单文件 SQLite，零外部数据库依赖即可运行）。
- **检索是探索循环**：模型自己找线索、沿关系补缺、回读原文核实（`read_source`）、主动放下旧材料并保留引用随时 `restore`，最终交付带引用的回答与完整执行轨迹。
- **经得起核查的 `v0.3.0` 冻结数据**（`DeepSeek-V4.1-Flash-1017` + 本地 `BGE-M3`、`state` 模式、默认提示词、单轮 `50K` 窗口）：
  - **MultiHop-RAG（2,556 题）**：回读片段 `Hits@10 93.79% / MRR@10 76.67%`、固定块 `Hits@10 93.08%`，题均 `54,667` token（较 `v3` 降 `37.2%`），无答案拒答/纠偏 `81.40%`。
  - **LoCoMo（1,986 题）**：全量严格语义正确率 `87.76%`，非对抗 `1,540` 题严格 `84.35%` / 二分类 `90.19%`，对抗 `446` 题严格 `99.55%`（拒答/纠偏行为 `87.89%`）。
  - **BEAM 100K / 500K（55 组对话 / 1,100 题）**：`79.62%`（`72,349` tok/题）→ `77.89%`（`70,530` tok/题，5× 长度下用量降 `2.5%`）。

```bash
python -m pip install "mcs-core[agent]==0.3.3"
mcs serve --demo --lang zh
# 打开 http://127.0.0.1:8000（零密钥离线体验图谱、原文来源与执行轨迹）
```

**给 Claude Code / Codex 加一份项目记忆——同样不需要 API Key。**

```bash
python -m pip install "mcs-core[mcp]"
mcs install-host --host claude   # 或 --host codex
```

一条命令注册只读的 `search` / `read_source` 工具和会话 hooks（开场简报旧笔记、每轮把最终回答存到本地）。不需要模型密钥、向量服务或配置文件。详见[MCP 接入](#mcp-接入claude-code--codex--claude-desktop)。

> **从 `0.1.x` 升级？** `0.2.x` 已统一到单一原生 `Graph` 内核（旧插件管线与 `SQLiteStore` 已移除）。旧插件库请使用只读重建命令 `mcs migrate --allow-estimate --source OLD.db --target NEW.db`，详见[迁移与兼容边界](docs/migration.md)。

## `v0.3.0` 冻结评测汇总

全部冻结评测基于 `mcs-core==0.3.0`（`DeepSeek-V4.1-Flash-1017`、本地 `BGE-M3`、`metacognition_mode="state"`、`50K` 检索窗口、默认提示词，无 `english_v3.json` 特配提示）。

| 评测集 | 规模 | 核心结果 | 题均 QA Token | 报告 |
|---|---|---|---:|---|
| **MultiHop-RAG** | 609 篇 / `2,556` 题（`2,255` 有效 + `301` 无答案） | 片段 `Hits@10 93.79%`、`MRR@10 76.67%`、`MAP@10 41.43%`；固定块 `Hits@10 93.08%`、`MRR@10 70.48%`；无答案拒答/纠偏 `81.40%` | `54,667`（较 `v3` `-37.2%`） | [报告](bench/multihop_rag/reports/full_v030_state_20261228.md) |
| **LoCoMo** | 10 会话 / `1,986` 题（`1,540` 非对抗 + `446` 对抗） | 全量严格 `87.76%`；非对抗严格 `84.35%` / 二分类 `90.19%`；对抗严格 `99.55%`（拒答/纠偏行为 `87.89%`） | `42,813` | [报告](bench/locomo/reports/full-official-v030-state-1540-20261228.md) |
| **BEAM 100K** | 20 会话 / `400` 题 | 主分 `79.62%`（`ordering` 辅助 `10.04%`，偏好遵循 `>96%`） | `72,349` | [报告](bench/beam/reports/beam-100k-500k-20261229.md) |
| **BEAM 500K** | 35 会话 / `700` 题 | 主分 `77.89%`（`ordering` 辅助 `8.54%`，矛盾消解 `82.86%`，总结 `70.80%`） | `70,530`（较 100K `-2.5%`） | [报告](bench/beam/reports/beam-100k-500k-20261229.md) |

- **口径说明与边界**：语义裁判与回答模型同属 `DeepSeek-V4.1-Flash-1017`（存在同源偏置风险）；动态回读片段（单次上限 `4,000` 字符，可跨块边界）与固定切块粒度不完全等价；`BEAM 1M / 10M` 尚未完成全量评测。
- 历史归档与分析：[V3 全量报告](bench/multihop_rag/reports/full_v3_20261220.md) · [图重建报告](bench/multihop_rag/reports/rebuild609_20261220.md) · [压缩与容量压测](bench/stress/report_20261220.md) · [工具影响分析](bench/reports/tool-impact-v030.md) · [模块贡献归因](bench/reports/component-attribution-20261229.md) · [v0.3.0 技术长文存档](docs/launch-article-zh.md)。

## 核心架构

```mermaid
flowchart LR
    A[原始文档] --> B[LLM 抽取与原文校验]
    B --> C[(原生 Graph 记忆层)]
    C --> D[实体与事实]
    C --> E[独立事件库]
    C --> F[原文证据与版本]
    G[用户问题] --> H[焦点与预算循环]
    H --> I[有界局部图读取]
    I --> J[原文精确回读]
    J --> K{证据是否充分?}
    K -->|否| H
    K -->|是| L[带引用回答 + 执行轨迹]
    D --> I
    E --> I
    F --> J
```

- **三类对象、无属性边、实体不直连**：只有实体（`entity`）、事实（`fact`，独立节点，至少连接一个实体，关系类事实可连接多个实体）与独立事件（`event`，触发器禁止 `UPDATE`），天然支持证据挂载、互斥与修订，不靠人工预设领域本体。
- **参与关系与可见方向分离（方向性压缩）**：`fact_entities` 永久保留语义参与关系，`adjacency` 管理可见有向出边；热点中心经语义审核与替代路径校验后只裁单侧出边，事件不参与压缩。实测连续写入压测移除 **`887` 条方向**、609 篇真实大图定向压缩移除 **`673` 条方向**（`19` 个被 `50K` 拦截的超大中心有 **`8` 个恢复完整送达**），均零非法边、SHA-256 前后完全一致（详见[压测报告](bench/stress/report_20261220.md)）。
- **逐字原文校验与版本不可变**：抽取结果必须定位到原文字符坐标，失败项入 `pending` 等待补抽；同 `(doc, chunk)` 禁止原地覆盖，变更需升版本。
- **克制消歧与主写/向量解耦**：同名不强行合并（显式标待区分）；触发器将变更写入 `vector_jobs` 异步建向量，向量故障平滑回退关键词，不阻塞主图提交。
- **有界工作记忆与可逆遗忘**：每轮围绕一个焦点受 `RequestBudget` 保护，通过 `focus_id` / `pending` / `conclude` / `restore` 切换与恢复；修正经独立复核并支持 `undo`。

## 五分钟快速开始

所有入门入口共享同一套三文档样例（*张三于 2022 年加入星海科技，正式编制在研发部；研发部下设智能平台组，负责人李四；2025 年 3 月张三临时借调至市场部，保留原编制*），并附带一个无答案问题（*李四入职时间与薪资*），用于直观演示跨文档核验、事实与事件分离、证据不足拒答与完整执行轨迹。

### 1. 安装

直接安装 PyPI 正式版（或从源码安装体验最新未发版提交）：

```bash
# PyPI（已验证离线演示与核心功能）
python -m pip install "mcs-core[agent]==0.3.3"

# 或源码安装
git clone https://github.com/Dhyana-c/MCS.git
cd MCS
python -m pip install ".[agent]"
```

可选依赖包括 `[local]`（内嵌 BGE-M3）、`[vector]`（HTTP 向量服务）、`[claude]`、`[yaml]`、`[mcp]` 和 `[dev]`。向量在各处都是可选项：核心包不依赖 `numpy` 或任何向量服务，所有默认命令走关键词（BM25）检索；已启用但连不上的向量服务也不会阻塞建图。

在源码目录执行 `python -m pip install ".[local]"`，再运行 `mcs demo --lang zh --embedding local` 即可用 CPU 体验向量检索。首次使用自动下载约 558 MiB 的模型和分词器。国内可先运行 `mcs models pull bge-m3 --source modelscope`。已有 HTTP 服务可继续用 `--vectors`。详见[本地模型配置和索引切换](docs/integration.md#向量与安装成本)。

### 2. 零密钥离线体验

```bash
# CLI：确定性建图 + 关键词检索 + 时间线 + 多跳路径
mcs demo --lang zh

# Web 四区面板：资料导入 / 记忆问答 / 图谱浏览 / 执行过程
mcs serve --demo --lang zh
# 打开 http://127.0.0.1:8000
```

离线演示的示例问答使用预设答案；导入自己的资料或自由提问需接入真实模型。Web 服务无身份认证，请仅在本机访问。

### 3. 接入真实模型

复制 `.env.example` 为 `.env`（已加入 `.gitignore`），统一配置这一组环境变量：

```env
MCS_PROVIDER=deepseek
MCS_MODEL=deepseek-v4-flash
MCS_API_KEY=sk-your-key
MCS_BASE_URL=https://api.deepseek.com
MCS_DB=./memory.db
MCS_ALLOW_ESTIMATE=1
```

检查环境并运行（`mcs doctor` 默认离线不发请求，显式加 `--live` 才测连通性）：

```bash
mcs doctor
python examples/quickstart.py --lang zh --real
mcs serve
```

Python 直接调用：

```python
from mcs import RequestBudget
from mcs_agent import create_agent

budget = RequestBudget(strict=False)  # 生产环境建议传入 counter=<服务端计数器>
agent = create_agent(
    "memory.db",
    provider="deepseek",
    model="deepseek-v4-flash",
    api_key="sk-your-key",
    budget=budget,
)
try:
    agent.memory.ingest_document(
        "张三于 2022 年加入星海科技，正式编制属于研发部。",
        "hr_record.txt",
    )
    print(agent.chat("张三的正式编制属于哪里？"))
finally:
    agent.memory.shutdown()
```

> `RequestBudget` 默认 `strict=True`（防止低估真实 token）。本地试用需显式传 `--allow-estimate` 或设置 `MCS_ALLOW_ESTIMATE=1`。

## MCP 接入（Claude Code / Codex / Claude Desktop）

安装 `pip install "mcs-core[mcp]"`，支持两种显式 stdio 模式：

- **宿主驱动无密钥模式（Preview · 待真机交互验收）**：无需额外 MCS API Key，默认物理只读，默认库位于项目外 `~/.mcs/projects/<hash>/memory.db`（`--allow-learn` 开启四阶段增量建图，`--allow-revise` 仅落 `pending` 提案并由 `mcs revisions` 人工审批）。默认 `core` 工具档只暴露 `search`、`read_source`、`restore`——冻结评测里九成以上调用和几乎全部被采用证据都来自前两个；需要 `associate` / `reason` / `timeline` / `events_for` / `recall` 时加 `--tools full`。单测与真实子进程 stdio 离线测试已通过，**尚未**在 Claude Code / Codex 真机交互会话完成端到端验收。

```bash
mcs install-host --host claude --dry-run
mcs install-host --host claude
mcs install-host --host claude --tools full   # 暴露全部原生只读工具
```

`mcs install-host` 不需要 API Key、模型或向量服务，同时写入两个零 LLM 的会话 hooks：`SessionStart` 注入项目记忆简报，`Stop` 把每轮最终回答存为带日期的笔记（常见密钥先脱敏，按会话归档——恢复或压缩的会话会先看到本会话的笔记）。`--no-capture` 只保留简报，`--no-hooks` 完全不装，`--recall` 额外注入与当前提示相关的笔记。hook 失败即放行（静默退出，不阻塞宿主），卸载只移除 MCS 写入的条目。

- **传统 YAML 模式（`query` / `ingest`）**：复制 [mcs.example.yaml](mcs.example.yaml) 为 `mcs.yaml`：

```json
{
  "mcpServers": {
    "mcs": {
      "command": "mcs-mcp",
      "args": ["--config", "/abs/path/to/mcs.yaml", "--allow-estimate"],
      "env": {
        "DEEPSEEK_API_KEY": "sk-your-key"
      }
    }
  }
}
```

详见 [MCP Server](docs/mcp-server.md)。

## 功能成熟度与验证状态

| 能力 | 状态 | 验证说明 |
|---|---|---|
| 原生 `Graph` 存储、原文坐标、离线演示 | 核心 | 自动化测试与离线冒烟已覆盖 |
| 有界焦点检索循环、`read_source` / `restore`、`state` 与互补重排 | 核心 | 已完成 `v0.3.0` 全量评测：MultiHop-RAG `2,556` 题、LoCoMo `1,986` 题、BEAM `100K/500K` `1,100` 题 |
| 派生记忆层（目录、`FrameStack`、阶段检查点 `final`、热点摘要、用户规则） | 核心 | 已在 LoCoMo `1,986` 题与 BEAM `100K/500K` `1,100` 题全量运行中使用 |
| 方向性压缩（`auto_split` / `maintain`）与 `repartition` | 核心 | 已用于全量 LoCoMo、BEAM `100K/500K` 及 609 篇大图压测（零断链、SHA-256 一致）；独立压缩开关在线消融待补 |
| 人工审批修订命令（`mcs revisions list/show/approve/reject/undo`） | 核心 | 单测与 BEAM `100K` 副本库修订表级核验通过 |
| 宿主驱动无密钥 MCP（`--host-native`、`learn`、`revise`、`mcs install-host`、`mcs-memory` Skill） | **Preview** | 单测与子进程 stdio 离线往返已通过；Claude Code / Codex 真机交互验收待补 |
| 自动原文复核修正（`auto_revise` / `Revisions.review`） | **实验性质** | 默认关闭；小样本故障注入与撤销已测，大规模收益与误判率尚未证明 |
| 可选一跳向量（`--vectors` / `[local]`）与 `generalize` | 可选 / **实验性质** | `generalize` 默认不暴露给 Agent/MCP |
| Web UI（`mcs serve`） | 本地体验 | 无认证，仅限本机 `127.0.0.1` |
| 多 `universe` / 跨 `universe` | 未实现 | 项目隔离靠独立 `--db` 文件，共享工具已隐藏并拒绝相关参数 |

详见 [已知问题](docs/known-issues.md)。

## 如何参与

欢迎提交 Issue、文档改进、宿主真机验收反馈（Claude Code / Codex）或小而聚焦的 PR：

- 从 [`good first issue`](https://github.com/Dhyana-c/MCS/labels/good%20first%20issue) 或 [路线图](ROADMAP.md) 挑选方向；
- 开发环境与最小验证命令见 [CONTRIBUTING.md](CONTRIBUTING.md)（含中文速查）。

## 相关产品与文档

- 个人记忆应用（碎片 / 整合 / 日记 / 召回 / 管理看板）：独立仓库 **[mcs-mem](https://github.com/Dhyana-c/mcs-mem)**（依赖 `mcs-core`）。
- 文档索引：[docs/INDEX.md](docs/INDEX.md) · [核心理念](docs/concepts.md) · [架构总览](docs/architecture.md) · [图模型](docs/graph.md) · [多跳检索](docs/retrieval.md) · [原文溯源](docs/provenance.md) · [API 参考](docs/api-reference.md) · [配置说明](docs/configuration.md) · [排障手册](docs/troubleshooting.md) · [迁移指南](docs/migration.md) · [评测](docs/evaluation.md) · [已知问题](docs/known-issues.md)。
- 贡献与协议：[CONTRIBUTING.md](CONTRIBUTING.md) · [MIT 许可证](LICENSE)。
