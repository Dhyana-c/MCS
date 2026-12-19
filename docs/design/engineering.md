# MCS 单 Graph 工程架构

工程现状说明 · [能力方案与共用边界](accuracy.md)

**当前只有一个核心：`Graph`。新版本是旧版本的替代升级，不是并行版本。** `create_mcs`、`Phase1Builder`、`MCS.ingest` 和 `create_agent` 等名称继续作为门面存在，但底层不再装配旧插件、旧存储或第二套查询引擎。旧插件库只允许通过只读、一次性、从原文重建的迁移入口进入新库；禁止双写和长期双格式运行。

## 1. 依赖方向与不变量

```text
CLI / Web / MCP / Python / benchmark
        │
        ├─ create_mcs / Phase1Builder / MCSBuilder
        │                    └─ MCS（兼容门面）─ Graph
        ├─ create_agent / AgentBuilder
        │                    └─ MemoryAgent ─ Graph + 公共工具
        └─ Graph（直接使用）
                             ├─ Writer：抽取、消歧、校验、原子写入
                             ├─ Store：实体、事实、事件、来源、修订
                             ├─ Index：关键词、向量、邻域排序、持久队列
                             └─ 查询、来源回溯、维护、摘要与诊断
```

每个实例只有一个 SQLite 存储、一个写入事务所有者和一套查询语义。Agent 的模型、请求预算和上下文装窗策略只控制探索过程，不切换底层数据实现。旧配置中无法映射的选项必须早失败，不能静默忽略。

核心数据约束保持不变：

- 实体与事实交替连接；事实至少引用两个不同实体，不能把旧任意边直接当成新事实。
- 抽取的名称、命题、事件时间和引用必须能在原文中定位；原文、哈希、文档坐标和证据区间同事务提交。
- 显式结构化事件的时间来自调用方；文档中的发生时间来自该事件自己的原文证据，不用导入时间替代业务时间。
- 来源按 universe 隔离；同名不是自动合并的充分条件，向量相似度也不能单独决定身份。
- 邻域压缩只改变可见投影，不删除原始事实参与关系；事件不参与摘要压缩。
- 主图提交不依赖向量服务成功。向量故障进入降级和持久队列，不回滚已经确认的原子图写入。

## 2. 保留门面及其原生落点

| 对外入口 | 当前实现 | 兼容边界 |
| --- | --- | --- |
| `Graph(path, ...)` | 原生核心 | 新库和原生库直接打开；旧插件库拒绝写入 |
| `create_mcs(...)` | `MCSConfig` → `Phase1Builder` → `MCSBuilder` → `MCS(Graph)` | 保留工厂名称和可映射参数；旧遍历限制、提示词覆盖、独立读写模型等无原生等价的配置明确报错 |
| `Phase1Builder(config)` | 原生配置构建器 | 注册表只返回能力说明，不实例化旧插件；自定义 import-path 插件不受支持 |
| `MCS.ingest(str / IngestInput, **metadata)` | `Graph.commit_structured` | 返回 `WriteContext` 形状，真实 ID 位于 `native_result`；不伪造旧 Node、Decision 或工作事件对象 |
| `MCS.search/associate/...` | 直接委托同一个 `Graph` | 查询没有第二个引擎或第二份数据 |
| `create_agent(...)` / `AgentBuilder` | 一个 `Graph`、一个模型适配器、`MemoryAgent` 和原生工具 | 旧 `storage=plugin` 不再运行；旧库必须先迁移 |
| `run_compaction` / `run_maintenance` | `Graph.maintain` | 默认计划和显式执行分开，不用旧维护插件链 |
| `shutdown()` | 关闭同一个 Graph 和附属资源 | 不执行 `save_full`，每次写入已同步提交 |

`WriteContext` 中保留的旧集合字段只用于结果形状兼容，原生写入保持为空。调用方需要实体、事实、事件和来源时，必须读取 `ctx.native_result` 或使用 Graph 的结构化结果，不应从渲染文本反推生产数据。

## 3. 完整建图能力

原生路径已经覆盖以下操作，不需要恢复旧写入管线：

- **单篇与批量**：`ingest`、`ingest_document`、`ingest_documents`；支持文档分块、universe、版本、原文位置和断点。
- **幂等与重放**：按 universe、文档、块和原文 SHA-256 判断重复；同坐标原文变化明确失败，禁止把新内容误当重放。
- **补全与修复**：`supplement`、`repair_pending` 只依据来源处理待补事实端点，不能借补全创造事件。
- **结构化事件**：`commit_structured` / `ingest_structured` 将显式事件、抽取结果、来源和证据原子提交。
- **修订**：实体合并、拆分、事实更正、事件替换、撤销和历史重定向经修订机制留痕，并重新校验来源。
- **维护与摘要**：`propose`、`compact`、`maintain`、`graph_summary`、`pressure`；付费维护必须显式授权。
- **诊断**：结构指标、来源完整性和数据库一致性检查可直接读取原生库，不需要旧插件。

写入流程为：抽取或接收结构化输入 → 校验引用和原文区间 → 收集身份候选并作语义消歧 → 创建或复用实体与事实 → 写入事件、来源、证据和待办 → 单事务提交 → 提交后处理向量任务。失败不能在评测脚本里被当作“跳过成功”。

## 4. 完整查询与 Agent 能力

Graph 公共查询原语包括：

| 操作 | 用途 |
| --- | --- |
| `search` | 关键词、向量或混合召回，支持 universe、类型、分页 |
| `associate` | 有界邻域、事实端点和可见方向探索 |
| `find_path` | 两个真实原生 ID 之间的有向路径 |
| `events_for` / `timeline` / `recall` | 实体相关事件、universe 时间线和有界回顾 |
| `evidence` / `read_source` | 从节点回到证据区间、块或完整原文 |
| `generalize` | 对明确给定的真实节点做只读语义归纳 |
| `graph_view` / `graph_summary` / `pressure` | Web 视图、确定性摘要和维护压力观察 |

`MemoryAgent` 复用这些原语，按工具名启用子集。工具结果中的 ID 必须来自本次真实渲染；benchmark 可以解析该文本以统计触达，但随后必须回查真实 Graph 记录和来源，不能构造旧 Node 充数。请求预算、PIN/UNPIN、焦点恢复、收尾和 `USED` 引用约束属于 Agent 工作集层，不改变图语义。

## 5. 旧库一次性迁移

命令：

```bash
python -m mcs migrate --allow-estimate --source OLD.db --target NEW.db
```

迁移原则：

1. source 和 target 必须是不同路径；source 以 SQLite `mode=ro` 打开，迁移前后比较完整文件哈希。
2. 只接受识别为旧插件布局的 source；target 只能是新库、空库或带匹配 checkpoint 的原生迁移目标。
3. 从 `document_chunks` 的**已验证原文**重新执行原生抽取。旧节点和旧边只用于判断来源 universe 等辅助信息，绝不直接转换成新事实。
4. 缺原文、哈希不符或 universe 歧义的块列入 `chunks_skipped` 和原因，不伪造迁移成功。
5. 每块更新 checkpoint，可断点续跑；重复块计入 replay，不重复抽取。
6. 完成后抽查 `read_source`，执行 `integrity_check` 和 `foreign_key_check`，再次确认 source 未变化，写 `report.json`。
7. 迁移报告中的 `legacy_nodes_not_converted` 明确提醒：旧拓扑没有被无损复制的承诺，新概念、事实、事件和向量由原文重建。

切换前必须停写并保留旧库备份。新库产生写入后不能简单删除旧库回滚；需要先冻结写入、保全新提交并制定增量恢复方案。本入口不提供双库同步，也不提供旧库在线读取模式。

## 6. Benchmark 与示例迁移

- MultiHop 建图直接使用原生文档表做幂等重放；同坐标原文变化抛错；模型调用逐行记录 system、user、raw、usage、延迟和异常。
- LoCoMo 使用原生 `event_ids`、显式 universe、事件证据和 `active_events` 自检；`force=True` 只重建确认的原生库，拒绝删除旧插件库。
- Golden Cage 和 Agent 建图钉死语料原文，记录真实原生来源坐标；检索触达来自实际渲染文本，再解析为真实原生记录。
- 已退役的旧提示词 A/B 和跨文档插件脚本只明确退出，不执行写入。新实验必须基于 `mcs.core.ingest` 和证据修订设计。
- 两个 `examples` 默认采用显式 mock 的确定性抽取。示例 resolver 只按精确名称复用实体，是 fixture 规则，不进入生产消歧算法；真实模型必须显式选择 real 模式。

## 7. 测试删除与改写原则

旧实现的删除伴随测试所有权调整，而不是简单降低覆盖率：

- 删除只验证旧插件注册、旧存储 CRUD、旧提示词解析、旧遍历内部状态、旧 `save_full` 生命周期的测试；这些实现已不存在，保留替身测试会制造“兼容仍在”的假象。
- 将门面测试改为断言所有入口只创建 Graph、旧库写入前拒绝、原生 ID 和同步提交可见、无法映射的配置早失败。
- 将来源、事件、邻域、修订、维护和 Agent 测试改为真实原生 SQLite／内存 Graph，不再用旧 Node 扩展字段模拟来源。
- 将 benchmark 测试改为真实原生事件和文档记录，并增加重放零重复抽取、原文变化失败、调用 JSONL、原生触达和旧库保护。
- 真实供应商集成和完整付费 benchmark 不属于默认离线测试；不能用 mock 通过推断线上抽取质量、模型成本或端到端准确率。

验证命令：

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/Scripts/python.exe -m pytest -p no:cacheprovider --collect-only -q
PYTHONDONTWRITEBYTECODE=1 .venv/Scripts/python.exe -m pytest -p no:cacheprovider -q
.venv/Scripts/python.exe -m ruff check mcs mcs_agent mcs_mcp tests --output-format concise
MCS_LLM_MODE=mock PYTHONDONTWRITEBYTECODE=1 .venv/Scripts/python.exe examples/basic_usage.py
MCS_LLM_MODE=mock PYTHONDONTWRITEBYTECODE=1 .venv/Scripts/python.exe examples/wiki_example.py
```

这些检查证明工程契约和离线行为，不等价于真实模型质量、完整 benchmark 指标、线上并发能力或迁移所有历史数据库的无损保证。
