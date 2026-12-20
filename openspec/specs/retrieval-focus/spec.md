# Retrieval, Focus & Request Budget Specification (v0.2.1)

## Purpose
Define the bounded-context Focus exploration loop in `mcs_agent` and strict final-payload admission control shared across agent and graph LLM calls.

## Requirements

### Requirement: Focus Working-Memory Loop
- `MemoryAgent` (`mcs_agent/loop.py` + `mcs_agent/focus.py` + `mcs_agent/attention.py`) SHALL execute multi-step retrieval over a single active focus per turn.
- Tool outputs archived during a query SHALL be addressable by `R` references (`restore(ref=..., offset=...)`); omitting `ref` lists archived records.
- Notes saved via `conclude` / `note` are working memory only and SHALL NOT replace verbatim source evidence.
- Final answers under the focus policy cite supporting source references (`[R1]`, ...), with `USED:` listing up to 10 relevant refs; gaps and conflicts MUST trigger further retrieval or explicit abstention rather than fabricated confirmation.
- Expanding a complete node that exceeds the working window SHALL surface `node_overflow` rather than silently truncating the node.

### Requirement: Shared RequestBudget Admission Control
- `RequestBudget` (`mcs/core/request_budget.py`) SHALL default to `strict=True`, `window=50000`, `working=50000`, `output=4096`, `margin=1024`, `total=262144`.
- In `strict=True` mode, calling `cost(payload)` without a callable `counter(payload) -> int` returning a positive `int` MUST raise `BudgetError`.
- In `strict=False` mode (explicit opt-in via `--allow-estimate`, `MCS_ALLOW_ESTIMATE=1`, or Python `RequestBudget(strict=False)`), cost estimation uses UTF-8 byte length of the JSON-serialized full payload (system instructions, tool schemas, messages, framing).
- Payloads with `count + output + margin > window` MUST raise `TooLarge` (not retried identically).
- Shared LLM adapters (`mcs/core/llms/`) SHALL enforce budget accounting via `bounded_chat` inside `request_scope`.
