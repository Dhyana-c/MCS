# OpenSpec Authoritative Specifications Index (v0.2.1)

> All specifications under `openspec/specs/` match the unified single-`Graph` runtime (`mcs-core==0.2.1`, starting from commit `47c2169`). Retired plugin-era specifications have been moved to [`openspec/archive/legacy-specs/`](../archive/legacy-specs/) for historical reference only.

## Source-of-Truth Hierarchy

1. Current code (`mcs/`, `mcs_agent/`, `mcs_mcp/`, `mcs_cli.py`, `pyproject.toml`, `tests/`).
2. Authoritative specs in this directory (`openspec/specs/`).
3. User and architecture guides indexed by [`docs/INDEX.md`](../../docs/INDEX.md).
4. Historical archives (`openspec/archive/legacy-specs/`, `openspec/changes/archive/`) — **never** treat archived designs as active requirements.

## Active Specifications

| Spec | Scope | Primary Code |
|---|---|---|
| [architecture.md](architecture.md) | High-level system architecture pointer & invariants | `mcs/`, `mcs_agent/`, `mcs_mcp/`, `mcs_cli.py` |
| [graph-core/spec.md](graph-core/spec.md) | Single `Graph` kernel, SQLite schema (`0x4D435332`), entity/fact/event model, directional compression, compatibility facades | `mcs/stores/graph_store.py`, `mcs/core/graph.py`, `mcs/presets/phase1.py` |
| [provenance-revisions/spec.md](provenance-revisions/spec.md) | Immutable documents, character-level evidence spans, `read_source`, `Revisions` (`propose`/`review`/`undo`), read-only legacy `migrate` | `mcs/core/provenance.py`, `mcs/core/revisions.py`, `mcs/core/migrate.py` |
| [retrieval-focus/spec.md](retrieval-focus/spec.md) | `MemoryAgent` Focus loop, bounded working memory, `restore`, `RequestBudget` strict admission | `mcs_agent/focus.py`, `mcs_agent/attention.py`, `mcs/core/request_budget.py` |
| [package-boundaries/spec.md](package-boundaries/spec.md) | Unidirectional `mcs_mcp -> mcs_agent -> mcs`, shared `mcs/core/llms/`, AST boundary tests | `mcs/core/llms/`, `mcs_cli.py`, `tests/test_public_facade.py` |
| [cli-config-onboarding/spec.md](cli-config-onboarding/spec.md) | Unified `mcs` CLI, `MCS_*` + `.env` config, `mcs doctor`, EN/ZH quickstart story, packaging extras | `mcs_cli.py`, `mcs/core/config_env.py`, `mcs/core/doctor.py`, `mcs/core/quickstart.py`, `pyproject.toml` |
| [web-ui/spec.md](web-ui/spec.md) | FastAPI HTTP routes, `/chat` compatibility contract, offline demo mode, four-panel static Web UI | `mcs_agent/app.py`, `mcs_agent/static/index.html` |
| [mcp-server/spec.md](mcp-server/spec.md) | `mcs-mcp` stdio server (`query` / `ingest`), `mcp>=1.0,<2.0` FastMCP pin, error isolation | `mcs_mcp/server.py` |
| [evaluation/spec.md](evaluation/spec.md) | `bench/` isolation, `bench/tests`, calibrated MultiHop-RAG disclosures, GitHub Actions CI | `bench/`, `.github/workflows/ci.yml` |

## Archives

- **Retired plugin-era specs (45 entries)**: [`../archive/legacy-specs/`](../archive/legacy-specs/)
- **Unimplemented proposal archived**: [`../changes/archive/2026-07-18-longmemeval-bench/`](../changes/archive/2026-07-18-longmemeval-bench/) (`bench/longmemeval/` currently holds data only; no Python runner exists)
- **Historical changes**: [`../changes/archive/`](../changes/archive/)
