# 图模型与建图

[文档索引](INDEX.md) · [核心理念](concepts.md) · [检索与上下文](retrieval.md) · [原文溯源](provenance.md)

本文说明 `Graph` 的数据约束和维护行为。先用下面的离线例子观察图，再决定是否调用模型建库。

## 不用密钥运行

在仓库根目录运行。demo 使用内存数据库和有明确证据的手工抽取结果，直接采用合成例子中经过确认的路径。真实维护时由模型审核候选。

```powershell
.venv\Scripts\python.exe -m mcs demo
.venv\Scripts\python.exe -m mcs demo --vectors
.venv\Scripts\python.exe -m pytest -q tests/test_graph.py tests/test_graph_integration.py
```

第二条需要可选依赖 `pip install -e ".[vector]"` 和本机 BGE-M3 服务。默认只在显式启用向量时访问 http://127.0.0.1:11345/v1/embeddings。会向该端点发送原始问题、检索词、节点及可见一跳、事件和原文片段。查询遇到服务故障会退回关键词检索，写入任务保留，可在服务恢复后重建。demo 的向量检查失败会报错，避免把降级当成功。

## 三类知识对象

| 对象 | 例子 | 保存和读取方式 |
|---|---|---|
| 实体 | 员工 A、部门 B、公司甲、公司乙 | 保留名称、别名和身份依据。不同实体可以同名 |
| 事实 | 「A 在部门 B 任职」 | 有独立 ID 和命题文本，至少关联两个不同实体。普通导航沿实体和事实交替展开 |
| 事件 | 「公司甲于 2024 年收购乙」 | 带时间依据的事实。独立保存原文、参与者和时间信息，通过事件抽样或时间查询读取 |

文档、分块和引文坐标用于证明知识来自哪里。它们不占据实体和事实之间的导航位置。模型需要读到关系的含义，因此不直接把 A 连到 B，也不用带属性的边表达「任职」。

### 一个事实有两种读法

[存储实现](../mcs/stores/graph_store.py)分别保存事实的参与实体（`fact_entities`）和当前可见方向（`adjacency`）。新增事实时，每个参与实体和事实之间都建立双向导航。图维护可以减少某一侧的可见出边，但参与关系仍在。

- 问「从这里能直接看到什么」，用 `graph.associate(id)` 读取中心与所有可见出邻居。
- 问「这条事实原本有哪些参与者」，用 `graph.associate(id, complete=True)` 核查语义关系。该视图不参与普通一跳向量编码。
- 问「凭什么这样说」，用 `graph.read_source(id)` 回读原文。版本、偏移和修正流程见[溯源说明](provenance.md)。

## 从原文到图

1. **登记来源。** 保存文档版本和分块位置。抽取结果要能定位到来源文字。引文存在只能验证出处，无法单独验证解释是否正确。
2. **抽取与消歧。** 模型识别实体、事实与事件。名称、别名和可选的自身向量用于寻找已有候选，再由模型结合上下文判断身份。不能仅凭同名自动合并两个部门。
3. **核对参与者。** 将片段内的引用解析成实体 ID 并去重。事实合并要求参与者集合一致。普通写入中不足两个实体的事实进入 `pending`，保留原始依据，等待补全。不要为了入图添加占位实体。
4. **写入与索引。** 新事实建立双向导航，事件写到独立事件表。内容或可见方向变化时，相关中心的向量进入更新队列。重复导入同一来源不应恢复已经裁掉的方向。

实现入口为 [Graph](../mcs/core/graph.py)、[Writer](../mcs/core/ingest.py) 和[端点补全](../mcs/core/supplement.py)。批量导入的具体命令见[下文](#批量导入与端点修复)。

## 压缩怎样改变可见方向

假设公司甲有很多员工。直接任职事实记为 F1。另两条有原文支持的事实是 F2「A 在 B 任职」和 F3「B 隶属甲」。B 必须是能核实身份的部门实体。

```text
初始   A ↔ F1「A 是甲的员工」↔ 公司甲

维护后 A ↔ F1「A 是甲的员工」→ 公司甲
       A ↔ F2「A 在 B 任职」↔ 部门 B ↔ F3「B 隶属甲」↔ 公司甲
```

只移除「公司甲 → F1」。从 A 经 F1 仍能到甲。从甲展开一跳时不再列出 F1，但仍能沿「甲 → F3 → B → F2 → A → F1」查回原事实。若公司甲只是与 B 合作，这条路径即使连通也不能证明雇佣关系。

`pressure()` 按完整可见视图计量 UTF-8 字节，包括同名身份提示。指定 `centers` 仅检查给定范围。自动写入维护只查本次涉及的实体与事实，别名歧义还可能影响其他中心，可定期全图检查。模型审核返回无效 JSON 或越界编号时，`maintain` 保留该次候选边，在中心结果中记录 `failed_reviews` 并继续其他中心。预算和存储错误仍会中止。

**维护条件。** 实体或事实的可见邻域过大时，`graph.propose(id)` 搜索共享路径。模型审核路径含义后，存储层在同一事务中检查替代方向仍可通行、旧路径依赖未被破坏。验证失败则回滚。可通过 `graph.store.undo(id)` 恢复该中心的裁边。撤销导航与撤销事实修正是两种操作。

优先复用已有公共关系。缺少 B 时，可以依据原文补抽 B、F2 和 F3，再重新评估。找不到可靠路径就保留原图，并检查维护结果中的 `needs_split`。不保证每个热点都能自动收敛。默认不开启付费自动维护，`--auto-split` 会增加模型调用。

## 事件的特殊规则

事件不参与裁边或归纳压缩。按实体用 `events_for` 随机抽样，单次不重复，多次可能重合。要复看同一批结果，恢复原记录。要查先后或限定日期，用 `timeline` 并按需翻页。随机样本不能用来证明某事从未发生。

事件时间支持不同粒度，已解析的范围使用左闭右开区间。未解析的时间不能用于区间筛选。区分事件发生时间和写入时间，更新较晚的记录不会自动推翻已有事实。冲突需要回读双方来源。

## 一跳索引与整组读取

[向量索引](../mcs/core/index.py)为实体和事实保留自身向量和可选的一跳向量。自身向量用于消歧。一跳向量按稳定顺序编码中心与全部可见出邻居，忽略入边和已裁方向。事件和原文块仅编码自身。

查询时，若有完整一跳向量，相似度由当前检索词对一跳的得分、原始问题对一跳的得分、检索词对中心自身的得分按 0.5、0.3、0.2 加权。混合检索还融合关键词排名。邻居可以重排，完整展开时不会因相关性低而省略。

一跳文本超过 8,000 个 UTF-8 字节或更小的 `view_bytes` 时，保留自身向量，不截断生成一跳向量。内容或方向变化后，旧的一跳向量在刷新前停用。服务恢复或更换编码模型后可运行 `reindex`。**向量编码的字节上限与模型请求的 token 窗口是两个独立限制。**

## 维护命令

以下示例需要已有的原生图库。将 `SOURCE_ID` 换成实际来源块编号。维护与补抽可能修改数据库，先在副本上检查结果。

```powershell
# 只生成候选统计，不发 LLM 请求
.venv\Scripts\python.exe -m mcs plan --db trial-graph.db
# 仅访问向量服务
.venv\Scripts\python.exe -m mcs reindex --db trial-graph.db
# 以下会调用 LLM 并修改试验库
.venv\Scripts\python.exe -m mcs supplement SOURCE_ID --db trial-graph.db --allow-estimate
.venv\Scripts\python.exe -m mcs maintain --db trial-graph.db --limit 2 --allow-estimate
```

## 批量导入与端点修复

先配置 MCS_MODEL、MCS_API_KEY 和 MCS_BASE_URL。目录模式读取当前层的 UTF-8 文本和 Markdown 文件，以文件名作唯一文档 ID。下面两条命令分别演示导入和补全。二者都会调用模型，按语料大小设置总预算。

```powershell
python -m mcs ingest ./articles --db memory.db --checkpoint ./jobs/import --workers 6 --resolve-workers 3 --vectors --allow-estimate --total 2000000
python -m mcs supplement --repair-pending --db memory.db --checkpoint ./jobs/repair --workers 6 --vectors --allow-estimate --total 2000000
```

- `agent.memory.ingest_documents([(doc_id, text)], checkpoint=...)` 复用单篇的原文登记、分块、校验和写入。抽取和消歧可以并发，提交时重新核对候选。无效条目保存在 quarantine 目录。需要同时补全本次导入的文档时，在 ingest 后加 `--repair-pending`。
- `agent.memory.repair_pending(source=None, workers=1, limit=None, checkpoint=None)` 默认处理全库缺失端点的事实。可传单个来源编号或编号列表，或在 supplement 后传一个 S 编号。按来源每批最多 16 条，要求原文、命题和引用一致，合并后端点仍不足的事实保留待查。此操作不改事件。普通 supplement 仍能从单段原文补抽遗漏的公共实体和事实。
- 同一任务复用同一私有目录。文件可能包含原文、模型输出和实体标识。修复固定首次选取的任务集合。新增文档或重试未解决项时用新目录。请勿并行启动多个写入进程。单次命令的调用预算由并发线程共享，再次启动会重新计量。
