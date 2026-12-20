# mcs-presets Specification

## Purpose
提供 Phase1Builder 构建器和 create_mcs() 快捷工厂函数，按插件类型注册表查找并组装默认插件，一键创建已初始化的 MCS 实例。
## Requirements
### Requirement: presets 模块提供 Phase1 默认构建器

`mcs/presets/phase1.py` SHALL 提供 `Phase1Builder` 类，实现 `get_plugin_class()` 方法（MCSBuilder 抽象契约），按 shared/write/read 分类分配默认插件；其 `build()` 通过内部动态创建的 MCSBuilder 子类完成全量组装（组合而非继承）。插件注册表的 import 路径 SHALL 从 `mcs.plugins.phase1.<plugin>` 更新为 `mcs.plugins.<type>.<plugin>`。

#### Scenario: Phase1Builder 查找插件类

- **WHEN** 调用 `Phase1Builder(config).get_plugin_class("alias_index")`
- **THEN** MUST 返回 `AliasIndexPlugin` 类
- **AND** 内部 import 路径 MUST 为 `from mcs.plugins.index.alias_index import AliasIndexPlugin`

#### Scenario: Phase1Builder 构建完整实例

- **WHEN** 调用 `Phase1Builder(config).build()`
- **THEN** MUST 返回已组装完成、可直接使用的 MCS 实例（store 初始化、双 PluginManager 插件注册与 `initialize_all`、QueryEngine/WritePipeline 构建、load-on-startup 均已在 `build()` 内完成，构造后无需再调 `initialize()`）

#### Scenario: 无 phase1 import 路径

- **WHEN** 检查 `mcs/presets/phase1.py` 中所有 import 语句
- **THEN** MUST NOT 存在 `from mcs.plugins.phase1` 形式的导入

---

### Requirement: presets 模块提供快捷工厂函数

`mcs/presets/phase1.py` SHALL 提供 `create_mcs()` 函数，接受 `write_llm`、`read_llm`、`db_path`、`token_budget` 等参数，返回已初始化的 MCS 实例。

#### Scenario: 一键创建 MCS（读写同模型）

- **WHEN** 调用 `create_mcs(llm="deepseek", db_path="test.db")`
- **THEN** MUST 返回已初始化的 MCS 实例
- **AND** `write_llm` 和 `read_llm` MUST 都指向 `deepseek_llm`

#### Scenario: 一键创建 MCS（读写不同模型）

- **WHEN** 调用 `create_mcs(write_llm="ollama", read_llm="deepseek", db_path="test.db")`
- **THEN** MUST 返回已初始化的 MCS 实例
- **AND** `mcs.write_llm.get_name()` MUST 返回 `"ollama_llm"`
- **AND** `mcs.read_llm.get_name()` MUST 返回 `"deepseek_llm"`

#### Scenario: 快捷工厂配置覆盖

- **WHEN** 调用 `create_mcs(token_budget=16000)`
- **THEN** 返回的 MCS 实例 MUST 使用 16000 作为 token_budget

---

### Requirement: presets 模块提供插件注册表函数

`mcs/presets/phase1.py` SHALL 提供 `get_phase1_plugin_registry() -> dict[str, type[Plugin]]` 函数，返回 Phase1 全部插件类映射。所有插件的 import 路径 SHALL 使用新的类型目录结构。

#### Scenario: 注册表完整性

- **WHEN** 调用 `get_phase1_plugin_registry()`
- **THEN** 返回的字典 MUST 包含以下插件类：
  - `source_tracking`, `summary`（shared）
  - `idempotency_check`, `fanout_reducer`, `graph_summary`, `summary_regen`（write，`summary_regen` 为 opt-in、默认链不含）
  - `alias_index`, `alias_entry`, `hub_fallback`, `priority_trim`（read）
  - `deepseek_llm`, `claude_llm`, `ollama_llm`（LLM）
- **AND** `sqlite_storage` 不是插件而是 Store 配置项（位于 `MCSConfig.plugin_configs`），不在该插件注册表中

#### Scenario: 注册表 import 路径正确

- **WHEN** 检查 `get_phase1_plugin_registry()` 函数内部
- **THEN** 所有插件 import MUST 使用 `from mcs.plugins.<type>.<plugin_name>` 格式
- **AND** MUST NOT 使用 `from mcs.plugins.phase1.<plugin_name>` 格式

---

### Requirement: Phase1 默认插件分配

`MCSConfig.knowledge_graph()` SHALL 按 shared/write/read 分类返回默认插件列表。`PHASE1_WRITE_PLUGINS` 默认列表 MUST NOT 加载 `summary_regen`——content 长度改由 `merge_content`（prompt 强化 + `max_len` 硬截断）一步保证，消除"压缩覆盖 content → summary_regen 检测长度变 → 再生摘要"的无收敛循环；`summary_regen` 插件类仍在注册表中（供手动 opt-in），但不再进入默认 write 链。

#### Scenario: shared_plugins 默认值

- **WHEN** 调用 `MCSConfig.knowledge_graph()`
- **THEN** `config.shared_plugins` MUST 包含 `["source_tracking", "summary"]`

#### Scenario: write_plugins 默认值

- **WHEN** 调用 `MCSConfig.knowledge_graph()`
- **THEN** `config.write_plugins` MUST 包含 `["idempotency_check", "fanout_reducer", "graph_summary"]`
- **AND** `config.write_plugins` MUST NOT 包含 `summary_regen`

#### Scenario: read_plugins 默认值

- **WHEN** 调用 `MCSConfig.knowledge_graph()`
- **THEN** `config.read_plugins` MUST 包含 `["alias_index", "alias_entry", "hub_fallback", "priority_trim"]`

#### Scenario: LLM 参数映射

- **WHEN** 调用 `MCSConfig.knowledge_graph(write_llm="ollama", read_llm="deepseek")`
- **THEN** `config.write_llm` MUST 为 `"ollama_llm"`
- **AND** `config.read_llm` MUST 为 `"deepseek_llm"`

#### Scenario: summary_regen 可手动 opt-in（仍注册）

- **WHEN** 调用 `get_phase1_plugin_registry()`
- **THEN** 返回的字典 MUST 包含键 `"summary_regen"` 指向 `SummaryRegenPlugin`
- **AND** `Phase1Builder(config).get_plugin_class("summary_regen")` MUST 返回 `SummaryRegenPlugin` 类
- **AND** 默认 `config.write_plugins` MUST NOT 加载 `summary_regen`（仅显式加入 `write_plugins` 时才跑）

### Requirement: summary_regen 退出默认 write 链

`PHASE1_WRITE_PLUGINS` 常量（`mcs/entities/config.py`）SHALL NOT 包含 `summary_regen`。content 的长度上限 SHALL 由 `merge_content` 单步保证（prompt 强化约 24 token + `max_len` 硬截断兜底），MUST NOT 依赖默认 write 链中的 `summary_regen` 进行二次摘要重生。`summary_regen` 插件文件与注册表映射 SHALL 保留（向后兼容、供显式 opt-in），MUST NOT 删除。

#### Scenario: 默认 write 链无 summary_regen

- **WHEN** 导入 `PHASE1_WRITE_PLUGINS` 并检查其内容
- **THEN** `PHASE1_WRITE_PLUGINS` MUST 等于 `["idempotency_check", "fanout_reducer", "graph_summary"]`
- **AND** MUST NOT 包含 `"summary_regen"`

#### Scenario: summary_regen 不在每次 ingest 默认触发

- **WHEN** 用默认 `MCSConfig.knowledge_graph()` 构建的 MCS 实例执行 `learn(content)`
- **THEN** 写管线 MUST NOT 调用 `SummaryRegenPlugin.run`（插件未在 `config.write_plugins` 中）

#### Scenario: summary_regen 文件与注册保留

- **WHEN** 检查 `mcs/plugins/maintenance/summary_regen.py`
- **THEN** 模块 MUST 存在，定义 `SummaryRegenPlugin`
- **AND** `get_phase1_plugin_registry()` 返回的字典 MUST 含 `"summary_regen": SummaryRegenPlugin`（仅显式 opt-in 时生效）

