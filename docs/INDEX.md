# MCS 文档索引

从[离线演示](graph.md#不用密钥运行)开始，无需密钥。已有库的用户请先确认存储格式。下面的核心文档描述原生 Graph，旧插件库的迁移与接口说明仍在调整。

## 核心文档

| 想解决的问题 | 从哪里读 |
|---|---|
| 为什么长期记忆可以大于上下文？哪些材料允许遗忘？ | [核心理念](concepts.md) |
| 实体、事实、事件怎样存？裁掉一个方向后如何找回原事实？ | [图模型与建图](graph.md) |
| 下一轮查什么？一个完整节点放不下怎么办？ | [多跳检索与上下文管理](retrieval.md) |
| 如何回到原始段落，检查或撤销修正？ | [原文溯源与修正](provenance.md) |
| Hit、Recall、引用覆盖各说明什么？怎样复测？ | [评测与能力边界](evaluation.md) |

## 操作与排查

- **建库**　[批量导入与端点修复](graph.md#批量导入与端点修复) · [一跳索引](graph.md#一跳索引与整组读取) · [图维护命令](graph.md#维护命令)
- **排查回答**　[检索追踪](retrieval.md#如何核查检索过程) · [执行回放](provenance.md#核查一次查询) · [证据缺口](evaluation.md#按证据缺口排查)
- **复现实验**　[评测目录](../bench/README.md) · [MultiHop-RAG 命令](../bench/multihop_rag/README.md) · [原文回读与重排报告](../bench/multihop_rag/reports/focus609.md) · [历次报告](../bench/multihop_rag/reports/index.md)

## 设计与计划

[能力提升方案](design/accuracy.md)保留实验前假设和后续方向，实际结果见[评测](evaluation.md)。[工程交接稿](design/engineering.md)记录统一接口方案和验收清单，涉及旧库与插件兼容的内容需对照迁移实现。设计稿中的建议不代表已发布功能。

## 接口与集成参考

以下页面尚待按统一内核复核，其中的插件注册、旧库直开和工具清单可能仅适用于旧版本。

- [上手指南](getting-started.md) · [API 参考](api-reference.md) · [配置](configuration.md)
- [Agent 与 Web](memory-agent.md) · [MCP 接入](mcp-server.md) · [常见问题](faq.md) · [已知问题](known-issues.md)

## 历史资料与仓库导航

旧文档保留原路径，方便查阅历史提交。有关当前图结构和检索流程的说明以本页的核心文档为准。

- 历史实现　[原架构总览](architecture.md) · [旧图模型](graph-model-design.md) · [插件体系](plugin-system.md) · [图检索提案](design/graph.md)
- 专项资料　[事实选择模型差异](select_facts_model_differences.md) · [宣传文设计框架](promotion-framework.md)
- 仓库　[README](../README.md) · [贡献指南](../CONTRIBUTING.md) · [变更历史](../CHANGELOG.md) · [许可证](../LICENSE)
- 规范　[OpenSpec 架构索引](../openspec/specs/architecture.md) · [能力规范索引](../openspec/specs/INDEX.md)
