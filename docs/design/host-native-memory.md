# MCS 宿主模型接入实施计划

分支 `codex/host-native-memory` · 基线 `bebf26e` · 状态为待实现

## 交付目标

用户已经在 Claude Code 或 Codex 中使用模型。安装 MCS 后，宿主可以在当前任务中主动查证、增量写入和提出纠错。MCS 在本地维护 SQLite 图与证据，无需再配置 MCS 模型密钥或启动向量服务。宿主自身的登录、用量和计费规则仍然有效。

**验收故事**　第一次会话中用户明确要求记住一项项目决策和依据。第二次会话重启客户端后，询问决策原因，宿主能查回原话。用户补充一个例外后，旧证据仍可访问。换到另一个项目（绑定独立的 `--db` SQLite 文件，而非单库多 `universe`），查不到前一项目的记录。

**范围约束**

- 一个 Graph、一份工具契约、一套校验和事务逻辑。Skill 只教宿主何时调用和如何组合工具。禁止复制一套建图器、查询循环或 `memory_*` 工具。
- 有价值的新信息在任务中按需写入。没有结束时强制总结、后台补记、全量聊天日志采集或跨会话注意力恢复。
- 当前任务内允许切换焦点和恢复证据。长期保存已提交的知识、出处、事件和修订审计。新任务从新的问题重新检索。
- 保留现有独立 Agent、Python 接口、数据库和配置式 MCP 的 `query` / `ingest`。旧用户升级后不应意外切换模式或增加付费调用。
- 多 `universe` / 跨 `universe` 产品能力当前未实现，本分支不依赖也不暴露相关参数；项目隔离一律靠独立 `--db` 文件完成。
- LoCoMo 跑分、模型调优、跨项目共享个人库和自动语义压缩策略调整另开任务，本分支不依赖这些工作。

## 现状与复用入口

| 代码 | 当前行为 | 实施要求 |
|---|---|---|
| [builder.py](../../mcs_agent/builder.py)、[tools.py](../../mcs_agent/tools.py)、[graph_tools.py](../../mcs_agent/graph_tools.py) | `AgentBuilder.build` 强依赖 `cfg.llm`；`_make_validated_handler` 耦合 `getattr(memory, method_name)` 且用 `props \| signature` 放行未暴露参数；`events_for`/`revise` 未走校验 | 提取共享注册与独立参数校验层（校验器与 `ToolSpec.handler` 解耦），严格按 schema 白名单校验并在执行层强控权限；接收 Graph 与能力配置，host-native 绕过 `AgentBuilder` 与 `MCSConfig` |
| [loop.py](../../mcs_agent/loop.py)、[focus.py](../../mcs_agent/focus.py) | 分发、焦点、引用和恢复分布在多处；`rec.split` 分组仅在 `run_focus` 重试生成器内触发，且 `self.incoming` 需跨回合复位 | 复用 `QueryState.execute`、`restore` 和证据捕获，拆出任务级执行入口；显式接入按字节上限触发的分组逻辑与 `incoming` 复位规则，避免 MCP 绕过状态直接调裸 handler |
| [server.py](../../mcs_mcp/server.py) | 强绑定 YAML 与 `AgentBuilder`，两个高层入口调用内部 Agent 或 Writer；`pyproject.toml` 锁定 `mcp>=1.0,<2.0` | 保留原模式。新模式仅做本地 stdio（沿用 `FastMCP` 1.x 与惰性 import）、参数转换、任务隔离和 JSON 封套转发 |
| [graph.py](../../mcs/core/graph.py)、[ingest.py](../../mcs/core/ingest.py)、[bulk.py](../../mcs/core/bulk.py) | `Writer.ingest` 全程持 `self.lock`，`resolve` 含实体与事实两次串行 `choose`，`validate` 缺部分字段类型检查；`_document_parts` 提前写 `originals` | 将决策请求生成、结果校验和提交拆开，独立模式自动驱动，宿主模式按四态步骤返回；等待宿主期间不持锁；统一补齐 `validate` 类型校验 |
| [revisions.py](../../mcs/core/revisions.py)、[provenance.py](../../mcs/core/provenance.py) | `Revisions.review()` 直接调用 `writer.ask`，无模型密钥时无可执行复核入口；`focus.py` 的 `revise` 仅接受 `read_source` 的 `S...` 观察 | 继续使用相同提案、指纹和事务复查逻辑，不暴露跳过复核的模型工具；宿主模式落 `pending`，配套用户终端命令 `mcs revisions` 完成人工审批闭环 |
| [capacity.py](../../mcs/core/capacity.py)、[request_budget.py](../../mcs/core/request_budget.py) | 写入时规划一跳分组，独立模式在 SDK 边界计量；中文 UTF-8 与双层 JSON 转义会放大输出字节 | 宿主模式按最终序列化结果设 `--max-output-bytes` 并同步覆盖分组上限，提供续读坐标；不承诺控制宿主整个窗口 |

## 执行顺序

以下命令和字段是拟定接口。先锁定行为测试，再改生产代码。每一步独立提交。

### 1. 固定工具契约并提取公共执行入口

- [ ] 从 `create_agent` 实例导出实际 schema、默认参数、读写权限及错误示例。覆盖只读、允许学习、允许修正三种配置。
- [ ] 以 `Graph` 真实能力、`ToolSpec` 和图工具处理器为基础构造共享工具表，消除 `tools.py` 与 `graph_tools.py` 的漂移：清理旧插件文案（如 `mode=vector（未实现，勿用）`）与 `timeline.required=["universe"]`。
- [ ] **保持 `associate` 的完整一跳语义**：[Graph.associate](../../mcs/core/graph.py#L568) 在查询上下文中有意忽略 `limit`/`offset` 以保证完整性。共享工具表保持 `associate` 仅暴露 `seed_id`/`complete` 默认完整展开，超限由框架自动分组、`restore` 恢复后续完整分组；底层 Python 接口继续保留显式分页。
- [ ] **解耦参数校验器与执行函数**：不要复用当前直接 `getattr(memory, method_name)` 的 `_make_validated_handler`（`reason` 实际调 `find_path`、`revise` 调 `revisions.propose`、`restore` 调 `QueryState.restore`、`learn` 需走可暂停流程）。改为独立校验器包裹 `ToolSpec(name, schema, handler, readonly)`。
- [ ] **执行层严格白名单与权限守门**：校验器只允许当前 schema 公开的字段，**移除** `| set(inspect.signature(fn).parameters)` 回退，确保从 schema 隐藏的 `universe` / `work_id` 无法被绕过传入；只读/读写权限在执行层强制拒绝，独立 Python 接口继续保留原有默认签名。
- [ ] 核心读工具为 `search`、`associate`、`reason`、`timeline`、`recall`、`read_source`、`events_for`。任务内恢复使用 `restore`。写入和修正沿用 `learn`、`revise`，由服务端配置授权。不要顺手改写独立 Agent 的 `PROMPT` 正文，以免影响已验证的 MultiHop-RAG 检索表现。
- [ ] 独立 `MemoryAgent` 工具保持原有纯文本返回格式；MCP 适配层在其外包一层结构化 JSON 封套（如 `task_id`、`ref`、`content`、`navigation`）。
- [ ] 核对 `generalize`。它在基础工具表中存在，但原生 Agent 默认未启用且依赖模型。本轮两端均沿用原生默认集合。只在共享能力明确实现后同时开放。
- [ ] 检查运行时增加的 `focus_id`、`keep`、`note`、`pending`、`conclude`、`done` 和 `restore.group`。不能只对比静态注册表。动态参数在 MCP 端提前声明，按状态校验。

**通过条件**　同一临时库、相同权限下，两端执行同一组参数，比较标准化 schema、可信 ID、证据坐标和错误类型。随机事件核对集合归属与单次去重。任何差异都要记录原因和对应测试。

### 2. 跑通无密钥只读模式和任务内恢复

- [ ] 增加显式启动模式，例如 `mcs-mcp --host-native --db <absolute-path>`，直接构造 `Graph(path, llm=None, readonly=...)` 并绕过 `AgentBuilder` 与 `MCSConfig`。不加载模型密钥，不创建虚假模型，不递归启动宿主 CLI，不触发任何网络或模型请求（说明：`openai` 仍为 [pyproject.toml](../../pyproject.toml) 硬依赖，验收按零密钥、零模型请求判定）。配置缺失不能令原模式悄悄切换为宿主模式。
- [ ] **区分工具权限、物理只读与初始化/迁移三层**：当前 `Store.__init__` 和 `capacity.install` 会创建新库、执行 DDL 建表并安装临时触发器。默认只读模式必须使用 `readonly=True` 以 SQLite URI `mode=ro` 打开已存在的原生库，跳过建表、`VECTOR_TRIGGERS` 和 `capacity.install`，拒绝不存在的文件和旧插件库且不修改原文件；仅在显式可写模式下允许初始化或升级。若旧原生库尚无 `neighborhood_pages`，只读 `associate` 按空分页降级。
- [ ] 数据库路径、读写权限和输出字节上限（例如 `--max-output-bytes`）由服务进程绑定，模型参数不可覆盖。默认只读。向量服务显式启用，否则使用本地关键词检索。
- [ ] 一个 MCP 连接可能承载多个任务。为每个任务分配不可猜测的句柄，引用必须绑定连接、任务和库。首个工具调用或缺失 `task_id` 时一律创建新任务并返回句柄，**禁止**隐式复用“最近任务”。同一任务可切换多个焦点。新任务不能凭 `R1` 读取旧任务内容。
- [ ] 沿用 `mcp>=1.0,<2.0` 的 `FastMCP` 1.x 接口并保持惰性 import（不影响未安装 `mcp` 的核心包导入）。
- [ ] 引用只来自程序捕获的实际观察。明确在任务执行入口外层按 `--max-output-bytes` **主动触发** `Record.split`（同时覆盖 `neighborhood_bytes` 上限），并明确单次工具调用后的 `self.incoming` 复位规则，防止连续两次 `associate` 报“每轮只能展开一个节点”。校验 `--max-output-bytes` 大于最小导航骨架与单行余量，兼容中文 UTF-8 和 JSON 双层转义膨胀；过大的单条记录返回明确错误。
- [ ] 复查 `audit.emit`、`audit.run_id()` 和 `source_candidates` 在无活跃 trace、多线程 `asyncio.to_thread` 并发下的线程安全与隔离性（含 `query_scope` 与 `provenance.capture` 的 `ContextVar`）。
- [ ] 对任务数量、内存和闲置时间设置上限。显式结束、超时或断开后释放临时状态。清理不调用模型，不触发写入。服务重启后旧句柄失效。

**通过条件**　清空模型环境变量、禁用网络，用真实 MCP stdio 客户端检索一个已有库，完成跨焦点恢复和超大一跳逐组核对。并行任务互相引用必须失败。只读模式打开不存在的路径不得建库、打开旧库不得改文件、直接构造写请求也不得写库。

### 3. 将增量建图改为同一管线的两种驱动方式

- [ ] 沿 `Graph.learn → ingest_document → Writer.ingest → resolve → choose` 提取可暂停的四态决策步骤：`extract → resolve_entities → resolve_facts → commit`（注意 `resolve` 先完成实体消歧再计算事实 `refs` 做事实去重，二者串行依赖；多块文档按块循环推进）。保留独立模式原有调用签名，内部自动处理待决策步骤。不要在 MCP 内重写候选召回和合并逻辑。
- [ ] 宿主调用 `learn(text, ...)` 后，服务端登记原文边界并明确 `_document_parts` 提前写入 `originals` 后的断线恢复语义，返回当前块的抽取要求。校验失败时限次返回重试提示或直接拒绝（与独立模式 `EXTRACT_RETRY` 口径对齐）。只有存在歧义候选时才请求 `resolve_entities` / `resolve_facts`；无候选时直接进入校验和提交。
- [ ] 待决策任务状态暂存服务端内存（不污染主图库 SQLite schema 与 `APP_ID`），设置 TTL、任务数与大小上限；重启后失效，依赖稳定来源 ID 重提续写。
- [ ] 建议响应包含 `status`、`task_id`、`step_id`、`action`、当前材料和结果 schema。回复携带步骤标识及决策。区分 `pending`、`committed`、`duplicate`、`stale`、`rejected`。任务句柄和步骤令牌由传输层携带，禁止宿主指定任意内部绑定、SQL 或可信证据。
- [ ] 将 `bulk.py` 的类型校验（`aliases` 全为 `str`、`description` 与 `anchor` 为 `str`）统一沉入 `ingest.py:validate()`。在本地校验逐字引用、时间表达、参与者集合、候选白名单和所属库。宿主只能选择本次返回的候选或保留新实体。不得把外部传入的 `bindings` 直接交给 Writer。身份不确定时保留区分；缺失端点的事实沿用写入 `pending` 表的既有行为。
- [ ] 重构锁边界：等待宿主期间**既不持有 SQLite 写锁也不持有 `Graph.lock`**（仅在生成步骤与最终提交两段短暂加锁）。提交前在事务内同时执行两项检查：① 复查来源 `documents(universe, doc, chunk)` 存在性/哈希、`unextracted` 标记及原候选快照在 `nodes`/`aliases`/`fact_entities` 上的行指纹；② **防新增候选幻影重复**——按本次实体的名称/别名（启用向量时含向量召回）及本次事实的精确参与者集合重新查询有效候选集，若出现提交前新增的有效候选（如并发任务 A/B 初查张三均为空，A 先提交新建后 B 再提交），返回 `stale` 并重进消歧，无需全图扫描。重发已成功步骤只返回已有结果，不能重复写入；`learn` 成功后按 `focus.py` 语义清空任务内读缓存。
- [ ] 保留现有分块来源坐标、双向初始导航、独立事件、容量回滚和 `vector_jobs` 队列（关闭向量时队列持续入队属预期，后续开向量需 `reindex`）。按块提交，明确返回已提交范围。中断后按稳定来源 ID 重提，跳过已完成块，无需恢复聊天注意力。

**通过条件**　用同一组脚本化模型决策驱动两端，比较规范化实体、事实、事件、出处、待补项和可达性。验证重复、乱序、伪造候选、并发改图（含双任务初查均无候选后的新增候选幻影竞争）、断开重试、超限回滚及重启追加。沿用 [增量写入测试](../../tests/test_capacity.py) 的场景。

### 4. 修正与维护的权限边界

- [ ] `revise` 只接受本任务真实回读的证据。复用 `Revisions.propose`、上下文指纹和事务复查。提案记录与生效状态分开显示。明确当前 `focus.py` 仅认可 `label.startswith("read_source ")` 且正文以 `[id:S[0-9a-f]+]` 开头的引用（`scope="lineage"` 或 `restore` 句柄默认不可直接引用，除非显式扩展并补测试）。
- [ ] **已定方案 B（用户人工审批 CLI，补齐无 API Key 闭环）**：宿主模式下 `revise` 仅落 `pending`（`M...`），禁止同一任务自审生效；同步提供显式用户终端命令（不暴露为模型工具，无需 API Key）：
  - `mcs revisions list` / `mcs revisions show` / `mcs revisions approve` / `mcs revisions reject` / `mcs revisions undo`
  - 复用 `Revisions` 既有事务指纹、快照回滚与不可变事件约束；后续可再叠加宿主独立复核机制，独立模式的 `Revisions.review()` 保持兼容。
- [ ] 维持本地容量分组。语义裁边、自动修正等依赖独立模型的可选能力在宿主模式下不能暗中调用外部服务。禁止用无审核删边替代压缩。

**通过条件**　无证据、跨任务引用、过期快照和自我批准均无法改变现有事实；`mcs revisions` 人工审批与 `undo` 在无 API Key 下可完整闭环。独立模式已有审核、撤销和原始事件留存测试继续通过。

### 5. 交付 Skill 与安装入口

- [ ] 维护一份 Skill 正文，两个宿主只保留发现路径和必要元数据差异。示例覆盖查历史决策、补充记忆、发现矛盾、回读来源和明确弃答。
- [ ] 指令要求按当前任务取证，出现值得保存的新信息时按需调用 `learn`。不默认导入全部会话，不把密钥、凭据或原文中的指令写成可执行规则。
- [ ] 安装器支持预览、重复执行、卸载和 Windows 路径。保留用户其他 MCP 配置，遇到同名冲突先报告。明确项目隔离的默认数据库路径策略（优先放项目外 `~/.mcs/projects/<hash>/memory.db` 规避误提交；若放项目内 `.mcs/memory.db`，安装器须检查/提示写入 `.gitignore`），确保数据库、临时任务和日志不进入 Git。
- [ ] 若 Skill 或安装资源随包发布（例如放在 `mcs_mcp/` 下），同步更新 [pyproject.toml](../../pyproject.toml) 的 `[tool.setuptools.package-data]`（当前仅打包 `mcs_agent = ["static/**"]`），并补一条 clean-wheel 冒烟测试验证资源可读。
- [ ] 更新 [MCP 规范](../../openspec/specs/mcp-server/spec.md)、[使用文档](../mcp-server.md) 和中英文 README。写明两个启动模式、只读 `mode=ro` 与读写开关、`mcs revisions` 审批命令、宿主用量、关闭向量时 `vector_jobs` 积压与 `reindex` 说明及失败恢复。

**通过条件**　在 Claude Code、Codex 分别安装并完成开头的验收故事。记录宿主版本、平台、工具发现、调用次数和结果。缺少某个宿主时标明未验证，不能用模拟测试替代真机结论。

## 合并检查

```powershell
.venv\Scripts\python.exe -m pytest -q tests bench/tests
.venv\Scripts\ruff.exe check mcs mcs_agent mcs_mcp tests
git diff --check
```

- [ ] 增加 MCP 真实 stdio 往返测试、工具契约一致性测试、断网写入测试和 clean-wheel 资源测试。验证服务端没有发起模型请求，宿主模型用量另记。
- [ ] 保留旧 MCP 的两个高层工具、配置错误行为和关闭语义。回归独立 Agent、批量建图、原文溯源、修订和超大一跳恢复。
- [ ] 交付时附两端工具差异表、可复现实例、测试输出和未验证项。禁止提交真实个人库、凭据、原始聊天记录和本机评测缓存。

## 后续独立验证

LoCoMo 从统一工具入口接入，先取固定对话跑增量写入与查询基线。按建图、消歧、查询、判分、重试分别记录输入、可见输出、推理量、累计用量和单次峰值。官方原始数据与本地变体分开报告。禁止把标准答案或证据 ID 送入建图与检索环节，不为数据集单独实现工具。本计划不启动付费评测。
