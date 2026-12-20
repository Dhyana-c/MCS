# MCS 文档索引

[README](../README.md) · [上手指南](getting-started.md) · 从[离线演示](graph.md#不用密钥运行)开始，无需密钥。已有旧插件库的用户请先参阅[迁移与兼容边界](migration.md)。

## 核心权威文档

| 主题 | 文档 | 解决的问题 |
|---|---|---|
| 核心理念 | [concepts.md](concepts.md) | 为什么长期记忆可以大于上下文？哪些材料允许遗忘？ |
| 架构总览 | [architecture.md](architecture.md) | 单一 `Graph` 内核、目录结构、SQLite 存储与兼容门面 |
| 图模型与建图 | [graph.md](graph.md) | 实体、事实、事件怎样存？可见方向如何压缩？批量导入与一跳索引 |
| 多跳检索与上下文 | [retrieval.md](retrieval.md) | 焦点切换、原文回读、请求预算与检索追踪 |
| 原文溯源与修正 | [provenance.md](provenance.md) | 文档版本、字符坐标、独立复核修正与执行回放 |
| 评测与能力边界 | [evaluation.md](evaluation.md) | Hit / Recall / 引用覆盖口径、复测步骤与 MultiHop-RAG 实测 |

## 工程、接口与集成

- **入门与速查**　[上手指南](getting-started.md) · [API 参考](api-reference.md) · [配置说明](configuration.md)
- **服务集成**　[记忆 Agent 与 Web](memory-agent.md) · [MCP Server](mcp-server.md)
- **兼容与排查**　[迁移与兼容边界](migration.md) · [已知问题](known-issues.md) · [常见问题](faq.md)

## 操作直达

- **建库**　[批量导入与端点修复](graph.md#批量导入与端点修复) · [一跳索引](graph.md#一跳索引与整组读取) · [图维护命令](graph.md#维护命令)
- **排查回答**　[检索追踪](retrieval.md#如何核查检索过程) · [执行回放](provenance.md#核查一次查询) · [证据缺口](evaluation.md#按证据缺口排查)
- **复现实验**　[评测目录](../bench/README.md) · [MultiHop-RAG 命令](../bench/multihop_rag/README.md) · [原文回读与重排报告](../bench/multihop_rag/reports/focus609.md) · [历次报告](../bench/multihop_rag/reports/index.md)

## 设计与计划

- [能力提升方案](design/accuracy.md)：实验前假设与后续方向（实际结果以[评测与能力边界](evaluation.md)为准）。
- [单 Graph 工程架构稿](design/engineering.md)：统一内核的设计边界与验收清单。

## 历史资料与仓库导航

旧文档保留原路径，方便查阅历史提交；现行行为一律以上方核心权威文档与当前代码为准。

- **历史实现（已退役）**　[旧图模型](graph-model-design.md) · [插件体系](plugin-system.md) · [图检索提案](design/graph.md)
- **专项资料**　[事实选择模型差异](select_facts_model_differences.md) · [宣传文设计框架](promotion-framework.md)
- **仓库**　[README](../README.md) · [开发指引](../CLAUDE.md) · [贡献指南](../CONTRIBUTING.md) · [变更历史](../CHANGELOG.md) · [许可证](../LICENSE)
- **规范**　[OpenSpec 架构索引](../openspec/specs/architecture.md) · [能力规范索引](../openspec/specs/INDEX.md)（已同步至 `0.2.1`；旧插件规范归档在 `openspec/archive/legacy-specs/`）
