# 从知识回到原文

[文档索引](INDEX.md) · [图模型](graph.md) · [检索追踪](retrieval.md#如何核查检索过程)

原生图存储保留文档版本、引文坐标和修正记录。默认查询不会启动永久纠错，执行日志也默认关闭。

## 核查一次查询

在已有模型配置下，使用单独的调试库记录本次查询。示例开启 UTF-8 字节估算。生产环境可以通过 Python 接口传入可信的 `RequestBudget(counter=...)`。

```powershell
python -m mcs_agent query "请核对这条事实与原文是否一致，发现明确抽取错误时提出修正" --db memory.db --trace-db trace.db --auto-revise --allow-estimate
```

Python 入口为 `create_agent(..., auto_revise=True, trace_path="trace.db", on_trace=...)`。设置工具白名单时需包含 `read_source` 和 `revise`。纠错开关独立于允许写入新文章的 `allow_learn`。只读部署请保持两个开关都关闭。

从查询结果读取 `run_id`、引用和 `revisions`。自然语言回答生成后才会启动独立复核，因此最终持久化结果以修正状态为准。复核使用同一模型的新请求，每次问答最多两项，沿用任务预算。预算或服务故障时建议留在 pending。

```powershell
python -m mcs source <节点ID> --db memory.db
python -m mcs history <节点ID> --db memory.db --html history.html
python -m mcs replay <run_id> --trace-db trace.db --html replay.html
python -m mcs review <修正ID> --db memory.db --allow-estimate
python -m mcs undo <修正ID> --db memory.db
```

请替换尖括号内的参数。去掉 `--html` 可获取 JSON。HTML 只读，导出时拒绝覆盖已有文件。调试库会记录问题、模型可见输出、原文、工具参数与结果。仅做常见凭据格式脱敏，数据库及导出文件都应按原文的敏感程度保管。回放直接读取历史执行记录，不重新调用模型。

## 原文坐标

`graph.ingest_document(text, doc, version="2026-12", chunk_chars=1400)` 在抽取前保存全文和分块方案。相同输入可重试。更新正文或改动分块布局时使用新版本，历史版本继续可查，系统不按时间判定真伪。CLI 对应 `ingest 文件名 --version 版本名`。

`graph.evidence(node_id)` 返回原文哈希、来源、引文、引文哈希、坐标类型和左闭右开的字符范围。坐标单位是 Python 字符。直接调用 `graph.ingest` 或来自旧库的独立分块使用块内坐标。未保存全文时不会猜测跨块顺序。用相同原文和切分方式重新执行整篇写入可以补齐旧分块的位置。

`read_source` 省略 scope 时保留原格式。指定 scope 后，quote 返回精确引文，context 可调整 before 和 after，paragraph 取换行边界，chunk 查看整块，document 按全文范围读取，lineage 查看变更。offset 按证据条目计，start 按所选阅读范围内的字符计，长文跟随 next_start 继续。

> **实验性质**：`auto_revise` 与 `Revisions.review()` 默认关闭，目前仅完成小样本故障注入与撤销测试，尚未在自然问答或大规模语料上验证误判率；无 API Key 宿主模式配套的人工审批命令 `mcs revisions list/show/approve/reject/undo` 同样处于实验阶段（见 [MCP Server](mcp-server.md)）。

## 自动修正的边界

- 模型引用本轮 read_source 返回的 R 编号提交建议。每个目标都必须有对应来源。复核读取库中相关原文及关联知识，拒绝凭空推断和用时间先后解决原文分歧。
- correct 支持修改事实表述、实体端点和事件时间。修正日期会新增事件并停用旧事件。旧记录仍可审计。merge 支持实体和端点一致的事实。split 按已有来源块拆分实体，无法确定归属时拒绝提交。
- 每次修改在事务中验证旧内容指纹、关联、压缩路径和一跳大小。依赖受影响节点的剪边会恢复，相关索引进入更新队列。超过 64 个相关对象或单对象超过 64 条证据的修改不会自动执行。对后续变更有影响的撤销会被拒绝。
- 缺端点记录可用 `python -m mcs supplement <来源块ID> --db memory.db --allow-estimate` 进行补抽。只有文字和引文一致且端点合法的修复才会清除对应待处理记录。
- 查询中沿用已有的 conclude 与 restore 管理临时结论和证据。临时推论不会自动写成长期事实。当前没有独立的多级推导事实库。

## 可重复的故障注入

`python -m bench.multihop_rag.revision_eval bench/multihop_rag/outputs/native02/graph.db bench/multihop_rag/outputs/new-repair` 需要配置 MCS_MODEL、MCS_BASE_URL 和 MCS_API_KEY。测试使用包含指定 Spotify 英文事实的图，先对源库创建 SQLite 备份，再在副本中注入否定错误。核对回答、修正后的文本、证据一致性与撤销结果。复核后测试副本会撤销修正以验证恢复，报告保留撤销前的结果。这是指定事实核查，不能据此推算自然问答的错误发现率。

## 背书与正式抽取

`SourceData` 保存的背书原文可以先用于溯源。之后按同一 universe、文档名、分块 ID 和正文正式摄入时，系统复用来源 ID 并执行抽取。成功后重复提交会跳过抽取，即使第一次抽取返回了空结果。失败时可重试。

旧 Graph 库首次打开时，系统把存在背书关联且没有直接抽取证据的原文标记为待抽取。旧库没有记录抽取状态，因此曾经抽取为空的这类原文可能在下次正式摄入时多抽取一次。没有留下背书关联的旧原文无法自动识别。

`MCS.ingest(..., version=...)` 的单块版本记录与知识写入共同提交。多块文档保留原有的逐块提交和续写机制。
