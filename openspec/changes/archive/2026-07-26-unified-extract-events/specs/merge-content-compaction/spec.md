## REMOVED Requirements

### Requirement: merge 后 content 超阈值时自动 LLM 压缩

二次 LLM 压缩已删除：`_dispatch_merge` 不再在语义合并之后调用 `gen_summary` purpose 对合并后 content 做压缩重写。原 requirement（base spec 中标题逐字为「merge 后 content 超阈值时自动 LLM 压缩」）整体移除，含其全部 Scenario（merge 后 content 未超阈值 / merge 后 content 超阈值触发压缩 / 压缩调用失败时不阻塞 merge / 压缩阈值可配置 / 压缩发生在索引更新之前）。content 长度有界改由 `merge_content` 一步保证（见 ADDED Requirements），不再依赖阈值触发的二次 LLM 压缩——消除「压缩覆盖 content → 长度变化 → 再压缩」的无收敛循环风险。

## ADDED Requirements

### Requirement: merge_content 一步保证 content lean（prompt ~24 token + max_len 硬截断兜底），无二次 LLM 压缩

`_dispatch_merge` 在将 `concept.content` 与目标节点 `content` **语义合并**（见 write-pipeline「merge 时 concept content 语义合并到目标节点」）时，MUST 经 `merge_content` 一步保证输出长度有界，MUST NOT 在语义合并之后再发起任何二次 LLM 压缩调用：

- `merge_content` 的 LLM purpose prompt（约 24 token）MUST 指示产出精简合并 content；
- `merge_content` 输出 MUST 施加 `max_len`（默认 120 字符）硬截断兜底；
- `_dispatch_merge` MUST NOT 调用 `gen_summary` purpose 或任何二次 LLM 压缩 purpose 对合并后 content 做压缩重写。

content 长度有界以 lean 不变量优先——由 `merge_content` prompt + 硬截断一次达成，不依赖二次 LLM 压缩。

#### Scenario: merge 后 content 未超 max_len

- **WHEN** `merge_content` 语义合并后的 `len(node.content) <= max_len`
- **THEN** write_pipeline MUST NOT 对 content 做任何截断或二次 LLM 调用
- **AND** `node.content` 保持 `merge_content` 语义合并后的值

#### Scenario: merge 后 content 超 max_len 触发硬截断

- **WHEN** `merge_content` 语义合并后的 `len(node.content) > max_len`
- **THEN** write_pipeline MUST 对 `node.content` 施加 `max_len` 硬截断（截断到 `max_len` 字符）
- **AND** write_pipeline MUST NOT 为此调用 `gen_summary` 或任何二次 LLM 压缩 purpose

#### Scenario: 不再二次 LLM 压缩

- **WHEN** `_dispatch_merge` 完成 `merge_content` 语义合并（无论是否触发硬截断）
- **THEN** write_pipeline MUST NOT 调用 `gen_summary` purpose 对合并后 content 做压缩重写
- **AND** 消除「压缩覆盖 content → 长度变化 → 再压缩」的无收敛循环

#### Scenario: max_len 可配置

- **WHEN** 配置中指定 `merge_content` 的 `max_len` 值
- **THEN** write_pipeline MUST 使用该值作为硬截断上限
- **AND** 默认值 MUST 为 120

#### Scenario: 截断发生在索引更新之前

- **WHEN** content 硬截断被触发
- **THEN** 截断 MUST 在 `_notify_indexes` 调用之前完成
- **AND** 索引系统拿到的是截断后的 content
