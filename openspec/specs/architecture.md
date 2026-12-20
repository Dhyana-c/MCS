# MCS Architecture Spec Pointer (v0.2.1)

MCS runs on a **single native `Graph` core** (`mcs.core.graph.Graph`) backed by SQLite (`APP_ID = 0x4D435332` in `mcs/stores/graph_store.py`).

- Full authoritative specification index: [INDEX.md](INDEX.md)
- Detailed architecture walkthrough: [docs/architecture.md](../../docs/architecture.md)
- AI development invariants: [CLAUDE.md](../../CLAUDE.md)

Core rules:
1. One runtime core (`Graph`), unidirectional dependencies (`mcs_mcp -> mcs_agent -> mcs`).
2. Legacy plugin databases (`storage_layout(path) == "plugin"`) MUST NOT be opened for writing in place; rebuild via read-only `mcs migrate`.
3. `RequestBudget` defaults to `strict=True`; approximate byte estimation requires explicit opt-in (`--allow-estimate` / `MCS_ALLOW_ESTIMATE=1`).
