# MCS — Maximum-Context Subgraph

[English](README.md) · **简体中文** · [文档索引](docs/INDEX.md) · [路线图](ROADMAP.md) · [安全说明](SECURITY.md)

**面向大模型的长期记忆引擎：让模型在有限上下文窗口内，持续探索不断增长的知识图谱。**

MCS 把上下文窗口视为有限的工作记忆，把长期知识存入单一原生 `Graph`（SQLite 持久化），由**实体、事实、不可变事件与原文证据**组成。查询时不是一次性塞入 top-k 切片，而是由模型围绕当前焦点按需展开局部子图、回读精确原文区间，并交付带引用与执行轨迹的回答。

> **从 `0.1.x` 升级？** `0.2.0` 已统一到单一原生 `Graph` 内核（旧插件管线与 `SQLiteStore` 已移除）。旧插件库请使用只读重建命令 `mcs migrate --allow-estimate --source OLD.db --target NEW.db`，详见[迁移与兼容边界](docs/migration.md)。

## 核心架构

```mermaid
flowchart LR
    A[原始文档] --> B[LLM 抽取与原文校验]
    B --> C[(原生 Graph 存储)]
    C --> D[实体与事实]
    C --> E[独立事件库]
    C --> F[原文证据与版本]
    G[用户问题] --> H[焦点与预算循环]
    H --> I[有界局部图读取]
    I --> J[原文精确回读]
    J --> K{信息充分?}
    K -->|否| H
    K -->|是| L[带引用回答 + 执行轨迹]
    D --> I
    E --> I
    F --> J
```

## 五分钟快速开始

所有入口共享同一套三文档故事（*张三于 2022 年加入星海科技，正式编制在研发部；研发部下设智能平台组，负责人李四；2025 年 3 月张三临时借调至市场部，保留原编制*），并附带一个无答案问题（*李四入职时间与薪资*）。

### 1. 安装

建议先从源码安装，方便直接运行仓库里的示例脚本、复制配置模板。

```bash
git clone https://github.com/Dhyana-c/MCS.git
cd MCS
python -m pip install ".[agent]"
```

0.2.0 发布到 PyPI 后，也可以单独安装软件包，运行 `python -m pip install "mcs-core[agent]>=0.2.0"`。0.1.x 使用旧版存储格式。

可选依赖：[vector]（numpy，本地 BGE-M3）、[claude]、[yaml]、[mcp]、[dev]

> 本地向量服务（`127.0.0.1:11345` BGE-M3）为**可选项**；首次体验只需一个支持 tool calling 的模型（或零密钥直接跑离线演示）。

### 2. 无密钥离线体验

```bash
# CLI：确定性建图 + 关键词检索 + 时间线 + 多跳路径
mcs demo --lang zh

# Web 四区面板：资料导入 / 记忆问答 / 图谱浏览 / 执行过程
mcs serve --demo --lang zh
# 打开 http://127.0.0.1:8000
```

离线演示的示例问答使用预设答案。导入自己的资料或自由提问请使用真实模型。Web 服务没有身份认证，建议只在本机访问。

### 3. 接入真实模型

复制 `.env.example` 为 `.env`（已加入 `.gitignore`），只需配置这一组统一变量：

```env
MCS_PROVIDER=deepseek
MCS_MODEL=deepseek-v4-flash
MCS_API_KEY=sk-your-key
MCS_BASE_URL=https://api.deepseek.com
MCS_DB=./memory.db
MCS_ALLOW_ESTIMATE=1
```

检查环境（默认离线不发请求；显式加 `--live` 才测连通性）：

```bash
mcs doctor
python examples/quickstart.py --lang zh --real
mcs serve
```

Python 直接调用：

```python
from mcs import Graph, RequestBudget
from mcs_agent import create_agent

budget = RequestBudget(strict=False)  # 生产环境建议传入 counter=<服务端计数器>
agent = create_agent(
    "memory.db",
    provider="deepseek",
    model="deepseek-v4-flash",
    api_key="sk-your-key",
    budget=budget,
    evidence_guidance=True,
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

> `RequestBudget` 默认 `strict=True`（防止低估真实 token）。本地 CLI/试用需显式传 `--allow-estimate` 或设置 `MCS_ALLOW_ESTIMATE=1`。

## 为什么需要 MCS？

- **有界上下文**：每轮围绕一个焦点展开完整节点和可见一跳，受 `RequestBudget` 保护，不静默截断关键条件。
- **方向性压缩**：热点中心经语义审核与替代路径校验后移除冗余出边（`fact_entities` 保留原始参与者，事件不参与压缩）。
- **注意力管理与可逆遗忘**：支持 `focus_id` / `pending` / `conclude` / `restore`，允许放下旧工作材料但保留可校验引用编号随时恢复原文。
- **原文溯源与可撤销修正**：抽取结果绑定版本与字符坐标；修正需基于本轮原文经独立复核（`auto_revise=True` 默认关闭）并支持撤销。

## MCP 接入（Claude Desktop 等）

安装 `pip install "mcs-core[mcp]"`，复制 [mcs.example.yaml](mcs.example.yaml) 为 `mcs.yaml`：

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

通过 stdio 暴露 `query(query)` 和 `ingest(text, work_id=None)`，详见[MCP Server](docs/mcp-server.md)。

## 评测数据（口径说明）

MultiHop-RAG 文档级检索评测（[focus609 报告](bench/multihop_rag/reports/focus609.md)、[对照报告](bench/multihop_rag/reports/retrieval_comparison_20261219.md)）：

| 指标 | 历史重试 + USED | 历史重试 + 原文重排 | 多跳回读 + 原文重排 |
|---|---:|---:|---:|
| Hit@10 | 100.00% | 100.00% | **100.00%** |
| Recall@10 | 87.28% | 90.88% | **91.62%** |
| All Hit@10（全部标准文档入前十） | 68.05% (115/169) | 75.74% (128/169) | **76.92% (130/169)** |
| MRR@10 | 94.98% | 94.87% | 93.21% |
| 可校验引用找齐文档 | 36.69% (62/169) | 36.69% (62/169) | **46.75% (79/169)** |
| 标准证据句召回 | 47.93% | 47.93% | **56.66%** |
| 引用文档精度（有引用题均值） | 82.98% | 82.98% | 74.97% |

阅读上述指标时请注意：
- 语料 609 篇，seed 42 抽样 200 题，**排名指标仅统计其中 169 道有答案题**（31 道无答案题单列）。
- 这是**文档级检索与引用指标**，不是“回答准确率 100%”（同批次另行模型判分正确率为 144/200 = 72.00%）。
- 原文重排在问答完成后针对已触达候选集执行；实验模型为 `DeepSeek-V4.1-Flash-1017`（关闭推理）+ 本地 `BGE-M3`。
- 数据记录于 `47c2169` 单 `Graph` 统一之前；离线排序回归已验证，新版本全量实测见[路线图](ROADMAP.md)。
- 成本与延迟（200 题首轮）：**均值 70,019 token/题**（多轮累计），**p50 39.45s / p95 62.98s**。

## 相关产品与文档

- 个人记忆应用（碎片 / 整合 / 日记 / 召回 / 管理看板）：独立仓库 **[mcs-mem](https://github.com/Dhyana-c/mcs-mem)**（依赖 `mcs-core`）。
- 文档索引：[docs/INDEX.md](docs/INDEX.md) · [核心理念](docs/concepts.md) · [架构总览](docs/architecture.md) · [图模型](docs/graph.md) · [多跳检索](docs/retrieval.md) · [原文溯源](docs/provenance.md) · [API 参考](docs/api-reference.md) · [配置说明](docs/configuration.md) · [迁移指南](docs/migration.md) · [评测](docs/evaluation.md) · [已知问题](docs/known-issues.md)。
- 贡献与协议：[CONTRIBUTING.md](CONTRIBUTING.md) · [MIT 许可证](LICENSE)。
