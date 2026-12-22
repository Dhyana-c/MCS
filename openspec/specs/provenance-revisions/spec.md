# Provenance, Step Ingest, Revisions & Migration Specification

## Purpose
Guarantee immutable source grounding, reusable four-stage pausable incremental ingestion, reversible evidence-backed revisions (both LLM-reviewed and model-free human-approved), and safe read-only migration from legacy plugin databases.

## Requirements

### Requirement: Immutable Documents and Character-Level Evidence
- Source chunks SHALL be stored in `documents` with `UNIQUE(universe, doc, chunk)` and immutable content. Changing text for an existing `(universe, doc, chunk)` MUST raise an error and require a new document version (`version=...`).
- Grounded spans SHALL be stored in `evidence(obj, source, start, end)` referencing `documents(id)`.
- Unresolved fact endpoints or extraction items SHALL be stored in `pending(source, raw, reason)` for later `repair_pending` / `supplement`.
- `Graph.evidence(node_id, offset=0, limit=5)`, `Graph.verify_source(span)`, and `Graph.read_source(...)` SHALL expose verbatim source text and coordinates without mutating documents.

### Requirement: Four-Stage Pausable Incremental Ingest (Experimental)
- `mcs/core/ingest.py` (`Writer`) SHALL expose shared helpers (`entity_groups`, `fact_groups`, `candidate_snapshot`, `check_pre_commit`, `_commit_tx`) reused by both standalone `Writer.ingest` and host-driven `mcs/core/step_ingest.py:IngestSessionManager`.
- `IngestSessionManager` SHALL execute `extract → resolve_entities → resolve_facts → commit` with in-memory pending state (no SQLite schema or `APP_ID` changes), bounded sessions/TTL/text size, step-local `k0`/`k1` candidate tokens, and idempotent replay of completed `step_id`s.
- Neither `Graph.lock` nor SQLite write locks SHALL be held while waiting for external host replies.
- Inside the commit transaction, `check_pre_commit` SHALL verify: (1) source existence/hash/`unextracted` state, (2) row fingerprints of previously offered candidates, and (3) **phantom new-candidate re-checks** for entity names/aliases (plus dense vectors when enabled) and exact fact participant sets, returning `stale` if a new valid candidate appeared.
- **Experimental status**: Unit-tested and verified over offline subprocess stdio; live interactive Claude Code / Codex validation is pending.

### Requirement: Source-Backed Revisions, Human Approval & Undo (Experimental)
- `Revisions` (`mcs/core/revisions.py`) SHALL support `history`, `list_revisions`, `show`, `propose`, `decide` (model-free human approval), `review` (LLM independent review), and `undo`, sharing `_finalize_decision` for transactional fingerprint validation and journaling.
- Every revision (`correct`, `merge`, `split`) SHALL cite verified source evidence from the current task/turn (`read_source` `S...` handles); self-approval by the proposing task is forbidden.
- Default query execution MUST keep `auto_revise=False`; trace persistence (`trace_path` / `--trace-db`) MUST default to disabled.
- `mcs revisions list / show` SHALL open databases physically read-only (`readonly=True`); `approve / reject / undo` require explicit user terminal invocation and never expose approval as a model tool.
- `undo` SHALL restore prior node/event/adjacency state recorded in `revisions.journal`.
- **Experimental status**: `auto_revise`, `Revisions.review()`, and the `mcs revisions` workflow are tested on small fixtures/fault-injection suites; large-scale false-positive rates and live host sessions remain unverified.

### Requirement: Read-Only Legacy Migration
- `mcs.core.migrate.migrate` (`mcs migrate --source OLD.db --target NEW.db`) SHALL open the legacy plugin database strictly read-only and rebuild a new native `Graph` database from preserved source text.
- Migration SHALL verify source integrity (SHA-256 including `-wal` sidecar when present), support resumable checkpoints, and require explicit `--allow-estimate` when no exact token counter is supplied.
- Migration MUST NOT modify or delete the source legacy database.
