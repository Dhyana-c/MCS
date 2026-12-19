# MCS 试用指南

包入口为 `mcs`，命令行入口为 `python -m mcs`。`mcs.create_agent` 与 `mcs_agent.create_agent` 使用同一个工厂。Web 和 MCP 复用 AgentBuilder。打开已有 SQLite 文件时先只读识别格式，不在插件表上创建同名图表，不复制数据。首次建库时，使用 model、provider 或注入 llm 默认创建实体事实图，原 llm_provider、llm_model 和 mcs_config 写法保留插件行为。可用 storage="graph" 或 storage="plugin" 明确指定新文件的存储格式。现有库与指定格式冲突时拒绝写入。

插件库沿用原有插件写入、原文和维护接口。传入 request_budget 即可进入有界焦点循环，支持整组读取、证据恢复及事件抽样。指定 embedding 后按插件可见关系计算向量，缓存仅在进程中保留。图存储使用持久向量索引及有向压缩。plan、reindex、maintain 和 supplement 仅用于图存储。更多设计见[评审稿](design/graph.md)。

## 多跳查询与原文复核

在有界查询循环里，`create_agent(..., evidence_guidance=True, on_trace=traces.append)` 会把尚未解决的线索和最多四份未读来源提示交给下一轮。插件库需同时传入 `request_budget=RequestBudget(...)`。该选项默认关闭，保留原查询提示词和四条复核策略。开启后，在搜索阶段缩短旧材料，复核时按焦点和文档选取 4 至 8 条记录，候选不足时取实际条数。新展开的节点始终整组装入，硬窗口放不下时报告预算错误。恢复原文先核对记录和存储中的区间摘要，图存储另核对版本。

`ChatTrace.observations` 记录工具实际返回的 ID 和区间，`source_flow` 区分候选建议、回读、入窗、移出、恢复和引用。入窗只统计能对齐原文的前缀，不把预览或笔记算作逐字证据。原文内容仍由原有工具和审计配置控制。带原文的追踪文件需妥善保管。

文档结果经 `on_trace` 交付。原 `ranked_docs` 和 `ranked_used` 的含义不变。新字段 `ranked_evidence` 在有结构化观测时，将实际引用的回读来源置前，再按当前候选内的 BM25 分数补齐。它只使用已有候选，首 256 篇每篇最多取 64 块、65,536 个字符，超出部分保持候选顺序。缺少原文时同分保持原顺序。排序过程不回填模型答案。详见[评测](../bench/multihop_rag/reports/focus609.md)。

## 不用密钥运行

在仓库根目录运行。demo 使用内存数据库和有明确证据的手工抽取结果，直接采用合成例子中经过确认的路径。真实维护时由模型审核候选。

```powershell
.venv\Scripts\python.exe -m mcs demo
.venv\Scripts\python.exe -m mcs demo --vectors
.venv\Scripts\python.exe -m pytest -q tests/test_graph.py tests/test_graph_integration.py
```

第二条需要可选依赖 `pip install -e ".[vector]"` 和本机 BGE-M3 服务。默认只在显式启用向量时访问 http://127.0.0.1:11345/v1/embeddings。会向该端点发送原始问题、检索词、节点及可见一跳、事件和原文片段。查询遇到服务故障会退回关键词检索，写入任务保留，可在服务恢复后重建。demo 的向量检查失败会报错，避免把降级当成功。

## 真实模型小样本

将 `MCS_API_KEY` 和 `MCS_MODEL` 配置到当前进程环境。CLI 不自动读取 .env。默认 provider 为 deepseek；也支持 openai、claude、ollama 和显式的 `--base-url`。检查 `MCS_BASE_URL` 是否指向预期服务，再使用真实凭据。仅将允许发送给模型的语料用于评测。

以下命令会发起模型调用。先评测三段合成语料；同一 db 再跑会复用建图结果。比较不同抽取版本时使用不同的空库。删除或替换原文前先保留旧库，当前不支持原地更改同一文档的片段。

```powershell
.venv\Scripts\python.exe -m mcs evaluate bench/graph_smoke.jsonl --db trial-graph.db --vectors --allow-estimate --limit 3 --turns 8 --total 262144
.venv\Scripts\python.exe -m mcs query "李四的正式编制在哪里？" --db trial-graph.db --vectors --allow-estimate
.venv\Scripts\python.exe -m mcs ingest example.txt --db trial-graph.db --vectors --allow-estimate
```

评测逐行报告回答、关键词命中、被引用证据中的关键词命中、调用数、模型报告的用量、时延和退出原因。最后一行汇总建图用量及保守预留。关键词匹配只能筛查明显退化，否定和归属是否正确需核对原文。CLI 会输出证据内容，请按原文的访问权限保管结果。工具未返回证据时不得把关键词命中视为有依据。

## 请求保护与焦点

- Python 默认严格模式。每次发送前检查适配器转换后的完整请求，包括 system、工具定义及参数、材料、生成上限。只有提供与端点匹配的可信计数器才允许发送。计数器签名为 `counter(payload: dict) -> int`，须包含服务端模板开销，返回输入 Token 上界。模型识别失败应抛异常。自定义裸 callable 在严格模式下拒绝发送。
- CLI 的 `--allow-estimate` 显式启用兼容模式，以请求 JSON 的 UTF-8 字节数估算。它通常偏保守，不提供供应商层面的绝对保证。默认工作预算和硬窗口均为 50000、输出预留 4096、余量 1024、总额度 262144。必须与目标模型实际窗口及最大输出匹配。每轮计算最终请求的输入，单独预留该轮的输出上限。整个任务按输入加最大输出预扣，服务返回完整 usage 后按实际输入和输出结算，缺失时保留预扣。累计开销不占下一轮的模型窗口。一次 evaluate 共享总额度。模型升级后重测。
- 每次 chat 新建查询档案。模型可随工具调用附带 focus_id、note、keep、done，使用 restore 分页浏览档案或恢复 R 编号。并行查询保留最近一批的短引用，最多保留四个焦点的原文引用，空间允许时附短原文。文档视图可折叠连续相同的句子，restore 的字符偏移始终对应未折叠的工具结果。连续两轮无进展时优先尝试 restore。旧分支长文离窗，证据仍在本次查询进程内。ChatTrace.evidence 保存实际引用的工具结果，调用方可自行设定保留期限。引用存在不代表结论语义正确。
- 插件配置可通过 `mcs_agent.builder.create_agent(..., request_budget=...)` 选择同一个焦点循环；不传时保留插件原有的查询行为。 `context_budget` 也可透传。焦点模式优先，建议二选一。严格模式只能保证已接入检查的适配器，第三方插件须自行接入，不要假定自定义网络调用受控。

```python
from mcs import Embedding, RequestBudget, create_agent

def run(db, model, key, count_request):
    traces = []
    agent = create_agent(db, model=model, api_key=key, embedding=Embedding(),
                         budget=RequestBudget(counter=count_request), on_trace=traces.append)
    try:
        return agent.chat("张三和李四是否在同一部门？请核对例外。"), traces[-1].evidence
    finally:
        agent.memory.shutdown()
```

## 推理与下轮输入

兼容 OpenAI 协议且支持 thinking 参数的端点，可用 CLI 的 `--thinking disabled` 或 Python 的 `create_agent(..., thinking="disabled")` 关闭推理。未设置时保持端点默认行为。使用前核对服务返回的 reasoning_tokens，字段缺失时保留未知状态。CLI 的 rounds 分别报告 input、output、reasoning、visible。output 含 reasoning，visible 为差值并包含工具参数。

查询只带入原始问题、工具定义和重新选择的工作材料。历史 reasoning_content 不进入后续请求，也不作为图中证据。当前轮若开启推理，其推理仍会占用本轮输出额度，不能从本轮安全预留中扣掉。详见[真实端点小样本](../bench/moyu_trial.md)。

## 图和维护

实体查事件调用 `graph.events_for(entity_id, limit=5)`，按实体在所属世界内随机抽取事件 ID，单次不重复，随后取回完整原文。多次抽样允许重合。查看第一次样本可在同一查询中用 restore，避免重新抽样。事件直接保存与来源匹配的 quote，不采用模型改写的 text，不合并多次发生，不参与图压缩。只有明确要求时间范围、先后或遍历全部时使用 timeline。长内容在窗口中可分段阅读，数据库中的事件保持原样。

- 默认查询 Agent 只读。显式批量写入使用 `agent.memory.ingest_document(text, doc, universe)`，默认按 2400 字符分块。每片独立提交，失败后同一文件可断点重跑。已核对的抽取可直接传 `Graph.ingest(text, data=..., bindings=...)`，格式见 [demo](../mcs/__main__.py)。bindings 只用于可信的本地 ID 对照。少于两个实体的事实保存在 pending 表，不制造占位节点。事件时间可用 date 和 through 指定首末年、月或日，存储为半开区间。未解析时间不参与区间筛选。
- 名称和近邻只产生候选，模型决定消歧。事实合并要求参与者集合相同。同一份原文或完全相同事实重复摄入不重开单侧断边。默认先核对片段引文是否存在；这不能替代语义核对。
- `graph.associate(id)` 整组返回中心与全部可见出边。`complete=True` 可查原始事实端点。非 Agent 调用显式传入 limit 时仍可分页。查询工具 reason 使用有向路径。事件走 timeline，写入记录走 recall。归属冲突不按新旧自动裁决。
- `graph.propose(id)` 返回共享路径候选，拓扑相通不自动证明语义正确。只有明确审核通过的候选才可交给 `graph.store.apply_cuts(plans)`。批量验证替代路径和旧依赖，失败回滚。用 `graph.store.undo(id)` 恢复该中心的方向。模型审核版使用 `graph.compact(id)`。显式维护任务为独立预算，不随每次查询运行。
- 复用现有公共知识优先。若原文有遗漏，可按 S 开头的来源编号运行 supplement，再重新评估路径。只补抽有原文依据的实体和事实。没有可靠公共结构时保持原图，维护结果用 needs_split 标出仍然过大的节点。暂不做无依据的自由归纳。

```powershell
# 只生成候选统计，不发 LLM 请求
.venv\Scripts\python.exe -m mcs plan --db trial-graph.db
# 仅访问向量服务
.venv\Scripts\python.exe -m mcs reindex --db trial-graph.db
# 以下会调用 LLM 并修改试验库
.venv\Scripts\python.exe -m mcs supplement SOURCE_ID --db trial-graph.db --allow-estimate
.venv\Scripts\python.exe -m mcs maintain --db trial-graph.db --limit 2 --allow-estimate
```

## 当前边界

图存储采用单进程写入。首次打开缺少一跳索引列的图文件会扩展向量列并将节点加入重建队列。插件库不做格式转换或双写。向量索引为内存精确扫描，模型指纹改变后需 reindex。大图要先测内存与尾延迟。默认不启用付费自动压缩。热点按估算字节数进入维护候选，允许存在尚未压缩的高出度节点。真实模型的合并误差、跨段代词、长文召回、归纳效果和单位正确答案成本仍待真实评测。

## 一跳索引与整组读取

已有的 vectors 行同时存储 V0 和 V1。实体消歧、事实合并只读 V0。V1 对中心和所有可见出边指向的邻居按稳定顺序共同编码，忽略入边、事件和原始端点旁路。查询时，V1 与当前检索词和原始问题的余弦相似度权重分别为 0.5 和 0.3，V0 与检索词的权重为 0.2。混合模式继续融合关键词名次。事件和文档片段只有自身向量。邻居按原始问题和焦点相关度调整顺序，不按相似度删减。

新增边、单侧断边、撤销及修改内容均使用原 vector_jobs 队列。未刷新期间禁用受影响的 V1。图层压缩会尝试刷新，直接操作 store 后可以调用 graph.index.refresh(16)。编码期间若邻居变化，放弃旧结果，保留任务。向量服务不在线时仍可按关键词查询。已有数据库建议先备份，然后运行 reindex。

一跳文本超过 8000 个 UTF-8 字节或更小的 view_bytes 时仅存 V0，不截断生成 V1。可用 --auto-split 启用写入后审核，最多检查四个受影响中心，各一轮。显式 maintain 可用 --split-rounds 指定每个中心的轮数。两者都可能额外调用模型，只能沿有证据且通过审核的替代路径断开单侧出边。自动审核失败时写入已提交，返回 maintenance_error。缺少真实中间节点时先用 supplement 补抽有原文依据的关系。

工作预算 --working 和硬窗口 --window 都包含输出预留和安全余量。若模型已确认支持 100000，可配置 --working 50000 --window 100000。查询每轮最多展开一个节点，节点中心和全部可见邻居始终作为不可拆的输入。先逐步移除可选历史，再使用硬窗口的预留空间，必要时收缩工具菜单。仅当整个请求通过适配器的检查后才发送。restore 也整组恢复节点，不接受非零偏移。若单个节点连同固定输入仍过大，拒发并报告 node_overflow。累计任务额度独立约束总调用量。只有严格模式及适配该端点的计数上界可以保证硬窗口安全。

## 查询中的注意力管理

每次调用 chat 都创建独立档案。问题始终原样发送，历史推理和模型草稿不会回填。模型通过 focus_id 指定当前焦点，可以在 search 上用 pending 注册多个待查焦点名。用同名 focus_id 和 done=true 关闭一项。若仍有明确登记的缺口且剩余轮次允许，程序会在第一次提前交卷时要求补查一次。普通工具调用产生的 open 列表仅供参考。

材料按以下规则进入窗口。

- 优先容纳待复核原文、最新工具结果、keep 保护的引用和当前焦点内的相关证据。排序使用焦点代表记录、否定和例外关键词、与问题和焦点的词项重合度、记录新旧程度。中文使用相邻双字匹配。该规则不需要额外模型调用。
- 其他焦点最多展示四份摘录。若空间不足，依次退化为短引用和档案目录。摘录从原文选取，不能视为已经证明的结论。切换搜索时可用 conclude 提交 topic、answer、exception 和 evidence 引用列表。程序检查引用是否存在，结论仍需核对。分页恢复按原始字符位置执行，完整文档页允许在展示时折叠连续重复句。
- 进度按工具种类及新增结果 ID 计算。更换关键词或焦点不会使相同结果变成新的证据。原文读取和搜索预览分别计算。read_source 在同一次查询中按参数缓存，成功写入后失效。events_for 每次仍重新抽样，重复事件只在本次展示中去重，R 编号保留完整返回。
- 只拿到原文片段的下一轮优先提供检索、原文和恢复工具。连续两轮没有进展时只提供 restore，第三轮仍无进展则收尾。达到轮次上限时不再提供工具。
- 多份原文需要综合时，在模型提前给出答案后最多增加一次无工具复核请求，仍受总预算和轮次限制。优先展示显式保护项及首份原文，最多四份。若该请求因预算不足无法发送，保留明确标记为未复核的初稿。此机制不能保证模型理解每个例外，也不会根据自然语言自动推断所有必查项。

ChatTrace.context_events 中的 restore 表示模型主动按编号回查，auto_restore 表示完整展示了程序选中的原文视图，partial_restore 表示仍有内容因长度被截断。展示成功不能证明模型已使用该证据。duplicate_evidence、cache_hit 和 pending_check 分别记录重复结果、原文复用和提前作答后的补查。

## 批量导入与端点修复

先配置 MCS_MODEL、MCS_API_KEY 和 MCS_BASE_URL。目录模式读取当前层的 UTF-8 文本和 Markdown 文件，以文件名作唯一文档 ID。下面两条命令分别演示导入和补全。二者都会调用模型，按语料大小设置总预算。

```powershell
python -m mcs ingest ./articles --db memory.db --checkpoint ./jobs/import --workers 6 --resolve-workers 3 --vectors --allow-estimate --total 2000000
python -m mcs supplement --repair-pending --db memory.db --checkpoint ./jobs/repair --workers 6 --vectors --allow-estimate --total 2000000
```

- 对图存储，`agent.memory.ingest_documents([(doc_id, text)], checkpoint=...)` 复用单篇的原文登记、分块、校验和写入。抽取和消歧可以并发，提交时重新核对候选。无效条目保存在 quarantine 目录。需要同时补全本次导入的文档时，在 ingest 后加 `--repair-pending`。
- `agent.memory.repair_pending(source=None, workers=1, limit=None, checkpoint=None)` 默认处理全库缺失端点的事实。可传单个来源编号或编号列表，或在 supplement 后传一个 S 编号。按来源每批最多 16 条，要求原文、命题和引用一致，合并后端点仍不足的事实保留待查。此操作不改事件。普通 supplement 仍能从单段原文补抽遗漏的公共实体和事实。
- 同一任务复用同一私有目录。文件可能包含原文、模型输出和实体标识。修复固定首次选取的任务集合；新增文档或重试未解决项时用新目录。请勿并行启动多个写入进程。单次命令的调用预算由并发线程共享，再次启动会重新计量。
- 插件库沿用 MCS 写入管线及其来源追踪和幂等插件，目录导入使用单线程。插件库没有原生图的 pending 表。两种库共用 MemoryAgent、检索排序和证据交付。设置请求预算后，context_budget 可进一步收紧日常请求，完整节点可以使用预留窗口。显式 USED 引用可在 ChatTrace.used_refs 查看，ranked_docs 和 ranked_used 分别记录按词法和证据优先排序的文档。

旧插件库如有 document_chunks 记录但缺少原文，可在备份后调用 `agent.memory.restore_sources([(doc_id, chunk_id, text)])`。使用建库时相同的分块和编码，逐项校验 UTF-8 SHA-256。只有编号和哈希一致且尚无正文时才更新，返回实际恢复条数。该操作不会重新抽取、补写关系或修改已有原文。
