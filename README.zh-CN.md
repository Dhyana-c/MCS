# MCS — Maximum-Context Subgraph

[English](README.md) · **简体中文** · [文档索引](docs/INDEX.md) · [路线图](ROADMAP.md) · [安全说明](SECURITY.md)

**面向大模型的长期记忆引擎：让模型在有限上下文窗口内，持续探索不断增长的知识图谱。**

张三被借调到市场部，正式编制还在研发部。问他借调去了哪里、编制归哪里，答案需要同时核对人事档案和借调通知。MCS 把实体、事实、事件和原文证据存入 SQLite，让模型沿关系查找线索，回到原文核对，并给出引用。

**无需密钥即可试用**。在 Python 3.10 及以上的虚拟环境中运行以下命令，打开 [本机演示](http://127.0.0.1:8000)。

~~~bash
python -m pip install "mcs-core[agent]==0.2.1"
mcs serve --demo --lang zh
~~~

离线示例使用预设回答，可查看图谱、来源和执行轨迹。自由提问和导入自己的资料需要[接入真实模型](#3-接入真实模型)，可能产生费用。Web 服务没有身份认证，请仅在本机访问。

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

## MultiHop-RAG 全量评测

使用 609 篇文章完成全部 2,556 道问题，模型为 DeepSeek-V4.1-Flash-1017（关闭推理），本地 BGE-M3。查询使用公开的 [V3 英文配置](bench/multihop_rag/profiles/english_v3.json)。以下检索指标通过官方证据文本匹配脚本计算，覆盖 2,255 道有答案题。

| 官方指标 | 实际回读片段 | 对应固定存储块 |
|---|---:|---:|
| Hits@10 | 94.81% | 93.04% |
| Hits@4 | 89.58% | 80.84% |
| MAP@10 | 36.39% | 31.63% |
| MRR@10 | 67.45% | 61.38% |
| 证据句召回率（附加指标） | 64.38% | 60.49% |

在早期 300 题开发样本之外的 1,975 道有答案题上，实际回读片段 Hits@10 为 94.48%，对应固定块为 92.56%。实际回读可能跨越分块边界，评测配置包含额外的证据核实提示。以上数字反映检索证据的能力。

全量平均每题累计输入与输出 87,115 token，16 并发下中位耗时 41.78 秒，P95 为 82.10 秒。详见[全量报告与复现命令](bench/multihop_rag/reports/full_v3_20261220.md)、[此前的图重建](bench/multihop_rag/reports/rebuild609_20261220.md)和[连续压缩与容量测试](bench/stress/report_20261220.md)。

## 相关产品与文档

- 个人记忆应用（碎片 / 整合 / 日记 / 召回 / 管理看板）：独立仓库 **[mcs-mem](https://github.com/Dhyana-c/mcs-mem)**（依赖 `mcs-core`）。
- 文档索引：[docs/INDEX.md](docs/INDEX.md) · [核心理念](docs/concepts.md) · [架构总览](docs/architecture.md) · [图模型](docs/graph.md) · [多跳检索](docs/retrieval.md) · [原文溯源](docs/provenance.md) · [API 参考](docs/api-reference.md) · [配置说明](docs/configuration.md) · [迁移指南](docs/migration.md) · [评测](docs/evaluation.md) · [已知问题](docs/known-issues.md)。
- 贡献与协议：[CONTRIBUTING.md](CONTRIBUTING.md) · [MIT 许可证](LICENSE)。
