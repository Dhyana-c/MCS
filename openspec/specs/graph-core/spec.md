# Graph Core Specification

## Purpose
Define the single native `Graph` runtime, SQLite schema invariants, physical read-only mode, transactional neighborhood capacity, ingestion guarantees, directional compression, vector indexing decoupling, and compatibility facades.

## Requirements

### Requirement: Single Native Runtime Core
- `mcs.core.graph.Graph` SHALL be the sole storage, ingestion, maintenance, provenance, and query core.
- Persistence SHALL live exclusively in `mcs/stores/graph_store.py` using SQLite application ID `APP_ID = 0x4D435332`.
- `create_mcs`, `Phase1Builder`, `MCSBuilder`, and `MCS` SHALL delegate to `Graph` as compatibility facades only; no second write or query engine SHALL exist.
- Unmappable legacy `MCSConfig` options (custom import-path plugins, `prompt_overrides`, `auto_persist=False`, non-default `max_rounds`/`max_accumulated_nodes`, distinct read/write LLMs) MUST fail fast in `MCSBuilder._validate()` before creating a database file.

### Requirement: Physical Read-Only Mode
- `Store(path, readonly=True)` / `Graph(path, readonly=True)` SHALL reject `:memory:`, missing files, and non-native/legacy databases without creating or modifying any file.
- Read-only connections SHALL use SQLite URI `mode=ro` with `PRAGMA query_only=ON`, skip schema DDL, `VECTOR_TRIGGERS`, and `capacity.install`, and raise `PermissionError` on `Store.write()` and `Graph.repartition()`.
- Older native v1 databases lacking `neighborhood_pages` SHALL degrade gracefully (`pages = {}`) inside read-only `Graph.associate()`.

### Requirement: Three Knowledge Object Types & Single-Space Reality Scope
- `nodes` SHALL store only `kind IN ('entity', 'fact')` keyed by `(universe, kind, signature)`.
- `fact_entities` SHALL link facts exclusively to entities in the same `universe` (enforced by trigger `valid_incidence`); entity-to-entity direct edges and property edges are forbidden.
- `events` SHALL reside in a dedicated table with trigger `immutable_event` rejecting `UPDATE`; `event_refs` links events to referenced nodes.
- Schema tables retain the internal `universe` column (default `REALITY = "__reality__"`), while multi-`universe` and cross-`universe` product features are **NOT implemented** and are hidden/rejected in shared Agent/MCP tools. Project isolation uses separate `--db` files.

### Requirement: Separation of Semantic Incidence, Visible Direction & Capacity (Experimental)
- `fact_entities` SHALL record immutable semantic participation; `adjacency` SHALL record currently visible directed navigation arcs (enforced against `fact_entities` by trigger `valid_arc`).
- Ingestion inserts bidirectional visible arcs for facts.
- Transactional neighborhood capacity (`mcs/core/capacity.py`) SHALL partition oversized one-hop views into `neighborhood_pages` without altering facts, events, or participation edges; `Graph.repartition(centers)` backfills old libraries without calling a model.
- Compression and maintenance (`propose` / `compact` / `maintain`) MAY remove one side of a visible arc only after recording an alternate path in `cuts` / `dependencies`, and MUST never remove `fact_entities` rows.
- Events SHALL never participate in graph compression.
- **Experimental status**: Directional compression (`auto_split` / `maintain` / `compact`) and `repartition` are verified offline for structure, reachability, SHA-256 invariance, and capacity delivery; online multi-hop QA after compression/repartition remains to be re-evaluated.

### Requirement: Ingestion, Endpoint Recovery, and Vector Decoupling
- `Graph` SHALL expose `ingest`, `ingest_document`, `ingest_documents`, `learn`, `commit_structured`, `ingest_structured`, `supplement`, and `repair_pending`.
- `mcs/core/ingest.py:validate()` SHALL enforce strict types for `aliases` (list of `str`), `description` (`str | None`), and `anchor` (`str | None`), shared by standalone, bulk, and host-driven ingestion.
- Primary graph commits MUST NOT depend on embedding service availability. Vector updates SHALL enqueue into `vector_jobs` via SQLite triggers (`vector_node`, `vector_added`, `vector_removed`, `vector_content`) for asynchronous `index.refresh` / `reindex`.
- When vector service is unavailable, `search(..., mode="hybrid")` SHALL fall back to keyword search.

### Requirement: Legacy Database Rejection
- `storage_layout(path)` SHALL inspect SQLite files read-only without creating files.
- Return values: `"graph"` (`APP_ID == 0x4D435332`), `"plugin"` (legacy `nodes` + `edges` with `node_class`), `None` (empty/missing), or `ValueError` (unrecognized schema).
- Opening a `"plugin"` database through `Graph` or normal CLI commands MUST be refused.

## Non-goals
- Reintroducing `WritePipeline`, `QueryEngine`, `PluginManager`, `SQLiteStore`, `InMemoryStore`, `MemoryStore`, `fanout_reducer`, `decide_hub`, or `EDGE_MUTEX`.
- Implementing multi-`universe` or cross-`universe` bridge product features.
