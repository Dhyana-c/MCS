# OpenSpec Authoritative Specifications Index

> All specifications under `openspec/specs/` match the current unified single-`Graph` `main` branch (`mcs-core` package version `0.2.1`, including post-`0.2.1` capacity/partitioning, full MultiHop-RAG `V3` evaluation, and experimental keyless host-native MCP). Retired plugin-era specifications live in [`openspec/archive/legacy-specs/`](../archive/legacy-specs/) for historical reference only.

## Source-of-Truth Hierarchy

1. Current code (`mcs/`, `mcs_agent/`, `mcs_mcp/`, `mcs_cli.py`, `pyproject.toml`, `tests/`).
2. Authoritative specs in this directory (`openspec/specs/`).
3. User and architecture guides indexed by [`docs/INDEX.md`](../../docs/INDEX.md).
4. Historical archives (`openspec/archive/legacy-specs/`, `openspec/changes/archive/`) — **never** treat archived designs as active requirements.

## Active Specifications

| Spec | Scope | Primary Code |
|---|---|---|
| [architecture.md](architecture.md) | High-level system architecture pointer, invariants & experimental status | `mcs/`, `mcs_agent/`, `mcs_mcp/`, `mcs_cli.py` |
| [graph-core/spec.md](graph-core/spec.md) | Single `Graph` kernel, SQLite schema (`0x4D435332`), physical `readonly=True`, transactional neighborhood capacity, directional compression (experimental) | `mcs/stores/graph_store.py`, `mcs/core/graph.py`, `mcs/core/capacity.py`, `mcs/presets/phase1.py` |
| [provenance-revisions/spec.md](provenance-revisions/spec.md) | Immutable documents, character-level evidence spans, four-stage `step_ingest` (experimental), `Revisions` (`propose`/`review`/`decide`/`undo`, experimental), read-only legacy `migrate` | `mcs/core/provenance.py`, `mcs/core/step_ingest.py`, `mcs/core/revisions.py`, `mcs/core/migrate.py` |
| [retrieval-focus/spec.md](retrieval-focus/spec.md) | `MemoryAgent` Focus loop, shared native tool contract & strict validator, `HostSessionManager` (experimental), `RequestBudget` strict admission | `mcs_agent/focus.py`, `mcs_agent/graph_tools.py`, `mcs_agent/host_session.py`, `mcs/core/request_budget.py` |
| [package-boundaries/spec.md](package-boundaries/spec.md) | Unidirectional `mcs_mcp -> mcs_agent -> mcs`, shared `mcs/core/llms/`, top-level `mcs_cli.py`, AST boundary tests | `mcs/core/llms/`, `mcs_cli.py`, `tests/test_public_facade.py` |
| [cli-config-onboarding/spec.md](cli-config-onboarding/spec.md) | Unified `mcs` CLI (incl. `revisions`, `install-host`), `MCS_*` + `.env` config, `mcs doctor`, EN/ZH quickstart, wheel packaging (`static/**` + `skills/**`) | `mcs_cli.py`, `mcs/core/config_env.py`, `mcs/core/doctor.py`, `mcs/core/quickstart.py`, `pyproject.toml` |
| [web-ui/spec.md](web-ui/spec.md) | Local-only FastAPI HTTP routes, `/chat` compatibility contract, offline demo mode, four-panel static Web UI | `mcs_agent/app.py`, `mcs_agent/static/index.html` |
| [mcp-server/spec.md](mcp-server/spec.md) | `mcs-mcp` dual stdio modes (legacy YAML + experimental keyless `--host-native`), `mcp>=1.0,<2.0`, bundled Skill & installer | `mcs_mcp/server.py`, `mcs_mcp/installer.py`, `mcs_mcp/skills/mcs-memory/SKILL.md` |
| [evaluation/spec.md](evaluation/spec.md) | `bench/` isolation, full MultiHop-RAG `V3` disclosures (2,556 questions), GitHub Actions CI | `bench/`, `.github/workflows/ci.yml` |

## Archives

- **Retired plugin-era specs (45 entries)**: [`../archive/legacy-specs/`](../archive/legacy-specs/)
- **Unimplemented proposal archived**: [`../changes/archive/2026-07-18-longmemeval-bench/`](../changes/archive/2026-07-18-longmemeval-bench/) (`bench/longmemeval/` holds data files only; no Python runner exists)
- **Historical changes**: [`../changes/archive/`](../changes/archive/)
