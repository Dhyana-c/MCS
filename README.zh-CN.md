# MCS — Maximum-Context Subgraph

[English](README.md) · **简体中文** · [设计手册](docs/system-design.md) · [文档索引](docs/INDEX.md) · [全量评测](bench/multihop_rag/reports/full_v3_20261220.md) · [路线图](ROADMAP.md) · [安全说明](SECURITY.md)

**面向大模型的有界上下文记忆引擎：不赌无限大窗口，也不做黑盒 Top-K 切片，让模型在有限工作记忆（如 `50K`）里主动探索可持续生长的知识图谱。**

- **图是长期记忆**：实体、事实、不可变事件与原文版本坐标分离保存，存储层与检索协议解耦（当前默认内置单文件 SQLite，零外部数据库依赖即可运行）。
- **检索是探索循环**：模型自己找线索、沿关系补缺、回读原文核实（`read_source`）、主动放下旧材料并保留引用随时 `restore`，最终交付带引用的回答与完整执行轨迹。
- **经得起核查的全量数据**：在 **MultiHop-RAG 官方全量 2,556 题**（609 篇文章，官方 `retrieval_evaluate.py` 原版算法评分全部 `2,255` 道有答案题）上，单轮窗口锁死 `50K`，**实际回读片段 `Hits@10` 达到 `94.81%`**、**对应固定存储块 `93.04%`**；剔除早期 300 题开发样本后的 **`1,975` 道未见新题**分别为 **`94.48%` / `92.56%`**。

```bash
python -m pip install "mcs-core[agent]==0.2.1"
mcs serve --demo --lang zh
# 打开 http://127.0.0.1:8000（零密钥离线体验图谱、原文来源与执行轨迹）
```

> **从 `0.1.x` 升级？** `0.2.x` 已统一到单一原生 `Graph` 内核（旧插件管线与 `SQLiteStore` 已移除）。旧插件库请使用只读重建命令 `mcs migrate --allow-estimate --source OLD.db --target NEW.db`，详见[迁移与兼容边界](docs/migration.md)。

## MultiHop-RAG 官方全量评测

使用 609 篇文章、全部 **2,556 道问题**（`2,255` 道有答案题：`comparison 856` / `inference 816` / `temporal 583`；另 `301` 道 `null_query` 全部跑完并由官方脚本自动排除）。模型为 `DeepSeek-V4.1-Flash-1017`（关闭推理），本地 `BGE-M3`，单轮请求与工作预算均为 `50K`，采用公开的 [V3 英文评测配置](bench/multihop_rag/profiles/english_v3.json)。

| 系统 / 口径 | 样本 | `Hits@4` | `Hits@10` | `MAP@10` | `MRR@10` | 证据句召回 |
|---|---:|---:|---:|---:|---:|---:|
| 原论文 `Voyage-02 + BGE-Reranker`（参考） | 全量 | 66.30% | 74.67% | 48.00% | 58.60% | — |
| 官方榜单参考 `Lumimax` | 全量 | — | 92.95% | — | 74.25% | — |
| **MCS — 实际回读片段** | **2,255 有效题** | **89.58%** | **94.81%** | **36.39%** | **67.45%** | **64.38%** |
| **MCS — 对应固定存储块** | **2,255 有效题** | **80.84%** | **93.04%** | **31.63%** | **61.38%** | **60.49%** |
| **MCS — 未见新题（剔除开发 300 题）** | **1,975 有效题** | — | **94.48% / 92.56%** | — | **66.79%**（片段） | **63.97%**（片段） |

- **成本与延迟**：全量平均每题累计输入输出 `87,115` token（`P50 = 100,390`），16 并发下中位耗时 `41.78s`、`P95 = 82.10s`，向量错误 `0`。
- **口径说明与已知边界**：以上是 **V3 英文评测配置**（含额外跨来源核实提示）下的**检索证据评分**，非端到端语义回答正确率，也不代表产品默认策略成绩；动态回读片段（单次上限 `4,000` 字符，可跨块边界）与固定切块粒度不完全等价；`MRR@10` / `MAP@10` 仍低于榜单参考与原论文重排基线；`301` 道无答案题均耗 `115,777` token 仍有较大止损空间；本轮 `associate` 仅调用 `0.046/题`，尚不能单独证明图遍历与压缩的独立收益。
- 完整明细与复现命令：[full_v3_20261220.md](bench/multihop_rag/reports/full_v3_20261220.md) · [图重建报告](bench/multihop_rag/reports/rebuild609_20261220.md) · [压缩与容量压测](bench/stress/report_20261220.md) · [技术长文稿](docs/launch-article-zh.md)。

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
python -m pip install "mcs-core[agent]==0.2.1"

# 或源码安装
git clone https://github.com/Dhyana-c/MCS.git
cd MCS
python -m pip install ".[agent]"
```

可选依赖包括 `[local]`（内嵌 BGE-M3）、`[vector]`（HTTP 向量服务）、`[claude]`、`[yaml]`、`[mcp]` 和 `[dev]`。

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

- **宿主驱动无密钥模式（实验性质 · Claude Code / Codex）**：无需额外 MCS API Key，默认物理只读，默认库位于项目外 `~/.mcs/projects/<hash>/memory.db`（`--allow-learn` 开启四阶段增量建图，`--allow-revise` 仅落 `pending` 提案并由 `mcs revisions` 人工审批）。单测与真实子进程 stdio 离线测试已通过，**尚未**在 Claude Code / Codex 真机交互会话完成端到端验收。

```bash
mcs install-host --host claude --dry-run
mcs install-host --host claude
```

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

## 功能成熟度与实验状态

| 能力 | 状态 | 验证说明 |
|---|---|---|
| 原生 `Graph` 存储、原文坐标、离线演示 | 核心 | 自动化测试与离线冒烟已覆盖 |
| 有界焦点检索循环与 `read_source` / `restore` | 核心 | MultiHop-RAG `V3` 2,556 题检索已完成；默认配置对照、回答准确率与独立语料待补 |
| 宿主驱动无密钥 MCP（`--host-native`、`learn`、`revise`、`mcs install-host`、`mcs revisions`） | **实验性质** | 单测与子进程 stdio 离线往返已通过；Claude Code / Codex 真机交互验收待补 |
| 方向性压缩（`auto_split` / `maintain`）与 `repartition` | **实验性质** | 离线结构、可达性、SHA-256 与容量探针已通过；压缩/分组后在线多跳问答待复测 |
| 原文复核自动修正（`auto_revise` / `Revisions.review`） | **实验性质** | 默认关闭；小样本故障注入与撤销已测，大规模误判率未验证 |
| 可选一跳向量（`--vectors`）与 `generalize` | 可选 / **实验性质** | `generalize` 默认不暴露给 Agent/MCP |
| Web UI（`mcs serve`） | 本地体验 | 无认证，仅限本机 `127.0.0.1` |
| 多 `universe` / 跨 `universe` | 未实现 | 项目隔离靠独立 `--db` 文件，共享工具已隐藏并拒绝相关参数 |

详见 [已知问题](docs/known-issues.md)。

## 相关产品与文档

- 个人记忆应用（碎片 / 整合 / 日记 / 召回 / 管理看板）：独立仓库 **[mcs-mem](https://github.com/Dhyana-c/mcs-mem)**（依赖 `mcs-core`）。
- 文档索引：[docs/INDEX.md](docs/INDEX.md) · [核心理念](docs/concepts.md) · [架构总览](docs/architecture.md) · [图模型](docs/graph.md) · [多跳检索](docs/retrieval.md) · [原文溯源](docs/provenance.md) · [API 参考](docs/api-reference.md) · [配置说明](docs/configuration.md) · [迁移指南](docs/migration.md) · [评测](docs/evaluation.md) · [已知问题](docs/known-issues.md)。
- 贡献与协议：[CONTRIBUTING.md](CONTRIBUTING.md) · [MIT 许可证](LICENSE)。
