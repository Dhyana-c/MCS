# MCS 文档索引

[README](../README.md) · [上手指南](getting-started.md) · 从[离线演示](graph.md#不用密钥运行)开始，无需密钥。已有旧插件库的用户请先参阅[迁移与兼容边界](migration.md)。

## 从整体设计开始

1. [MCS 设计手册](system-design.md)用一份任职通知串起建图、热点处理、检索、上下文与修正。可同时运行 [离线示例](../examples/inspect_memory.py)。
2. [记忆层、开关与刷新策略](memory-layers.md)解释各层何时生成、哪些默认启用、改动后是否需要重建。
3. [架构总览](architecture.md)定位入口、源码和数据库表。[评测与能力边界](evaluation.md)说明怎样验证变化。

## 核心参考文档

| 主题 | 文档 | 解决的问题 |
|---|---|---|
| 核心理念 | [concepts.md](concepts.md) | 为什么长期记忆可以大于上下文？哪些材料允许遗忘？ |
| 架构总览 | [architecture.md](architecture.md) | 单一 `Graph` 内核、目录结构、SQLite 存储与兼容门面 |
| 图模型与建图 | [graph.md](graph.md) | 实体、事实、事件怎样存？可见方向如何压缩？批量导入与一跳索引 |
| 多跳检索与上下文 | [retrieval.md](retrieval.md) | 焦点切换、原文回读、请求预算与检索追踪 |
| 原文溯源与修正 | [provenance.md](provenance.md) | 文档版本、字符坐标、独立复核修正与执行回放 |
| 评测与能力边界 | [evaluation.md](evaluation.md) | Hit / Recall / 引用覆盖口径、复测步骤与 MultiHop-RAG 实测 |

## 工程、接口与集成

- **入门与速查**　[上手指南](getting-started.md) · [Python SDK](python-sdk.md) · [API 参考](api-reference.md) · [配置说明](configuration.md)
- **服务集成**　[安装与接入](integration.md) · [记忆 Agent 与 Web](memory-agent.md) · [MCP Server](mcp-server.md)
- **兼容与排查**　[迁移与兼容边界](migration.md) · [排障手册](troubleshooting.md) · [已知问题与验证状态](known-issues.md) · [常见问题](faq.md)

## 操作直达

- **建库**　[批量导入与端点修复](graph.md#批量导入与端点修复) · [一跳索引](graph.md#一跳索引与整组读取) · [图维护命令](graph.md#维护命令)
- **排查回答**　[检索追踪](retrieval.md#如何核查检索过程) · [执行回放](provenance.md#核查一次查询) · [证据缺口](evaluation.md#按证据缺口排查)
- **复现实验**　[评测目录](../bench/README.md) · [MultiHop-RAG 命令](../bench/multihop_rag/README.md) · [原文回读与重排报告](../bench/multihop_rag/reports/focus609.md) · [历次报告](../bench/multihop_rag/reports/index.md)

## 仓库导航

- **仓库**　[README](../README.md) · [路线图](../ROADMAP.md) · [开发指引](../CLAUDE.md) · [贡献指南](../CONTRIBUTING.md) · [变更历史](../CHANGELOG.md) · [许可证](../LICENSE)
- **规范**　[OpenSpec 架构索引](../openspec/specs/architecture.md) · [能力规范索引](../openspec/specs/INDEX.md)（已同步至当前 `main`；旧插件规范归档在 `openspec/archive/legacy-specs/`）
