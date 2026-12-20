# batch-neighbor-traverse Specification

## Purpose
定义批量邻居扩展遍历策略，优化 `_traverse` 阶段的 LLM 调用效率。在 token 预算允许的前提下，将多个节点及其邻居合并后一次 LLM 调用，减少遍历过程中的延迟和成本。

## Requirements

### Requirement: _traverse 采用批量邻居扩展策略

`_traverse` MUST 以 `purpose=select_facts_write` 进行**事实 BFS**：每访问一个节点，渲染其**活跃双向视图**（出事实 + 入事实 + 层级邻居）为统一编号的事实条目供 LLM 选取。多个待扩展节点的视图在总 token ≤ 预算余量内 MAY **合并进一次 LLM 调用**（按层级分批，富余合并）。遍历阶段的事实筛选用 `select_facts_write`（双角色输出 result+frontier）；`select_nodes` 仍服务于种子筛选（SeedSelectorPlugin），不在遍历阶段使用；`select_nodes_batch` 已不再被 `_traverse` 调用。

#### Scenario: 批量合并减少调用

- **WHEN** 多个节点的活跃视图合计 ≤ 预算余量
- **THEN** 框架 MUST 合并为一次 `select_facts_write` 调用，而非每节点一次

#### Scenario: 超预算时按层切分

- **WHEN** 合并视图超过预算
- **THEN** 框架 MUST 按层级切分为更小批次

---

### Requirement: 批量扩展按层（BFS round）推进

The system SHALL advance `_traverse` by layers (BFS rounds): each round processes all nodes in the current frontier, then `round += 1` before the next round; `round` 即 BFS 深度、`round >= max_rounds` 即停。frontier 中节点仅存引用、不携带 per-node depth 字段。

#### Scenario: 每轮处理当前 frontier 全部节点

- **WHEN** a batch expansion round executes
- **THEN** the framework MUST process all frontier nodes of the current round, then `round += 1` before the next round

#### Scenario: round 计数即 BFS 深度

- **WHEN** the round counter reaches `max_rounds`
- **THEN** traversal MUST terminate（round == BFS 深度）

---

### Requirement: 批量调用失败时回退到逐节点处理

当批量 `select_facts_write` 调用解析失败时，框架 MUST 回退到**逐节点** `select_facts_write`（单节点活跃双向视图），保证遍历不因单次批量失败而中断。

#### Scenario: 解析失败逐节点回退

- **WHEN** 批量 `select_facts_write` 返回无法解析
- **THEN** 框架 MUST 对该批每个节点单独发 `select_facts_write` 调用

---

### Requirement: 批量打包按活跃区预算切批

The system SHALL pack batches greedily against the active region budget: stop adding centers when `cur_tok + next_est > active_budget`（`active_budget = token_budget.T - used_tokens`，满额剩余预算、无固定 20% 余量）。

#### Scenario: 打包阈值为活跃区预算

- **WHEN** checking the batch packing condition
- **THEN** the framework MUST stop adding centers when `batch_tokens > token_budget.T - used_tokens`

#### Scenario: 单节点超 active_budget 自成一批

- **WHEN** a single center's view already exceeds `active_budget`
- **THEN** it MUST form its own batch（贪心切批、不预留固定余量）
