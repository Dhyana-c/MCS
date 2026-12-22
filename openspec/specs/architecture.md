# MCS Architecture Spec Pointer

MCS runs on a **single native `Graph` core** (`mcs.core.graph.Graph`) backed by SQLite (`APP_ID = 0x4D435332` in `mcs/stores/graph_store.py`).

- Full authoritative specification index: [INDEX.md](INDEX.md)
- Detailed architecture walkthrough: [docs/architecture.md](../../docs/architecture.md)
- Feature maturity & experimental status: [docs/known-issues.md](../../docs/known-issues.md)
- AI development invariants: [CLAUDE.md](../../CLAUDE.md)

Core rules:
1. One runtime core (`Graph`), unidirectional dependencies (`mcs_mcp -> mcs_agent -> mcs`).
2. Legacy plugin databases (`storage_layout(path) == "plugin"`) MUST NOT be opened for writing in place; rebuild via read-only `mcs migrate`.
3. `Graph(..., readonly=True)` / `Store(..., readonly=True)` MUST open existing native databases physically read-only (`mode=ro`, `PRAGMA query_only=ON`) with zero DDL or side effects.
4. Multi-`universe` / cross-`universe` product features are NOT implemented; project isolation uses separate SQLite `--db` files.
5. `RequestBudget` defaults to `strict=True`; approximate byte estimation requires explicit opt-in (`--allow-estimate` / `MCS_ALLOW_ESTIMATE=1`).
