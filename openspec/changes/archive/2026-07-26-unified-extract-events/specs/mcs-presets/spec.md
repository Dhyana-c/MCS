## MODIFIED Requirements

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

## ADDED Requirements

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
