# Retrieval, Focus, Shared Tool Contract & Request Budget Specification

## Purpose
Define the unified native tool contract, bounded-context Focus exploration loop, task-scoped host session layer, and strict final-payload admission control shared across standalone Agent, host-native MCP, and graph LLM calls.

## Requirements

### Requirement: Shared Native Tool Contract & Strict Validator
- `mcs_agent/graph_tools.py` (`build_native_tools`, `validate_tool_args`, `enforce_tool_permission`) SHALL be the single source of truth for native `Graph` tool schemas, strict validation, and authorization across both `MemoryAgent` and `HostSessionManager`.
- Validation SHALL check **only** exposed schema properties (never falling back to `inspect.signature`), rejecting undeclared fields such as `universe`, `work_id`, `associate.limit`, `associate.offset`, or raw `revise.sources`.
- `associate` SHALL expose `seed_id`, the optional hub-ranking `query`, and `complete` to preserve complete one-hop semantics in Agent/MCP flows; underlying Python `Graph.associate` retains explicit pagination for non-agent callers.
- `reason` delegates to `Graph.find_path`, `revise` delegates to `Graph.revisions.propose` (only with runtime-resolved `read_source` handles), and `generalize` remains excluded by default.
- Write authorization (`allow_learn`, `allow_revise`) SHALL be enforced at execution time regardless of schema visibility.
- Standalone `MemoryAgent` preserves its existing `PROMPT` text and plain-text tool outputs; MCP adds a JSON envelope outside it.

### Requirement: Focus Working-Memory Loop
- `MemoryAgent` (`mcs_agent/loop.py` + `mcs_agent/focus.py` + `mcs_agent/attention.py`) SHALL execute multi-step retrieval over a single active focus per turn.
- Tool outputs archived during a query SHALL be addressable by `R` references (`restore(ref=..., offset=..., group=...)`); omitting `ref` lists archived records.
- Notes saved via `conclude` / `note` are working memory only and SHALL NOT replace verbatim source evidence.
- Final answers under the focus policy cite supporting source references (`[R1]`, ...), with `USED:` listing up to 10 relevant refs; gaps and conflicts MUST trigger further retrieval or explicit abstention rather than fabricated confirmation.
- Expanding a complete node that exceeds the working window SHALL trigger complete-row group partitioning or surface `node_overflow` rather than silently truncating records.

### Requirement: Task-Scoped Host Session Manager (Experimental)
- `mcs_agent/host_session.py` (`HostSessionManager`) SHALL isolate query state per unguessable `task_id` handle with bounded task count and idle TTL eviction.
- Omitting `task_id` SHALL always create a new task (never reusing the last task); cross-task `R` references and unknown `task_id`s MUST fail.
- Oversized atomic neighborhood outputs SHALL actively trigger `Record.split` to fit `max_output_bytes` with `navigation.next_restore`; `self.incoming` resets between MCP request/response calls so consecutive `associate` or `restore(group=...)` calls succeed.
- **Experimental status**: Unit-tested and verified over offline subprocess stdio; live interactive Claude Code / Codex sessions pending.

### Requirement: Shared RequestBudget Admission Control
- `RequestBudget` (`mcs/core/request_budget.py`) SHALL default to `strict=True`, `window=50000`, `working=50000`, `output=4096`, `margin=1024`, `total=262144`.
- In `strict=True` mode, calling `cost(payload)` without a callable `counter(payload) -> int` returning a positive `int` MUST raise `BudgetError`.
- In `strict=False` mode (explicit opt-in via `--allow-estimate`, `MCS_ALLOW_ESTIMATE=1`, or Python `RequestBudget(strict=False)`), cost estimation uses UTF-8 byte length of the JSON-serialized full payload (system instructions, tool schemas, messages, framing).
- Payloads with `count + output + margin > window` MUST raise `TooLarge` (not retried identically).
- Shared LLM adapters (`mcs/core/llms/`) SHALL enforce budget accounting via `bounded_chat` inside `request_scope`.
