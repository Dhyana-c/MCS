# Provenance, Revisions & Migration Specification (v0.2.1)

## Purpose
Guarantee immutable source grounding, reversible evidence-backed revisions, and safe read-only migration from legacy plugin databases.

## Requirements

### Requirement: Immutable Documents and Character-Level Evidence
- Source chunks SHALL be stored in `documents` with `UNIQUE(universe, doc, chunk)` and immutable content. Changing text for an existing `(universe, doc, chunk)` MUST raise an error and require a new document version (`version=...`).
- Grounded spans SHALL be stored in `evidence(obj, source, start, end)` referencing `documents(id)`.
- Unresolved fact endpoints or extraction items SHALL be stored in `pending(source, raw, reason)` for later `repair_pending` / `supplement`.
- `Graph.evidence(node_id, offset=0, limit=5)`, `Graph.verify_source(span)`, and `Graph.read_source(...)` SHALL expose verbatim source text and coordinates without mutating documents.

### Requirement: Source-Backed Revisions and Undo
- `Revisions` (`mcs/core/revisions.py`) SHALL support `history`, `propose`, independent `review`, and `undo`.
- Every revision (`correct`, `merge`, `split`) SHALL cite source evidence from the current turn and pass independent review before mutation. Insufficient or conflicting evidence MUST be rejected.
- Default query execution MUST keep `auto_revise=False`; trace persistence (`trace_path` / `--trace-db`) MUST default to disabled.
- `undo` SHALL restore prior node/event/adjacency state recorded in `revisions.journal`.

### Requirement: Read-Only Legacy Migration
- `mcs.core.migrate.migrate` (`mcs migrate --source OLD.db --target NEW.db`) SHALL open the legacy plugin database strictly read-only and rebuild a new native `Graph` database from preserved source text.
- Migration SHALL verify source integrity (SHA-256 including `-wal` sidecar when present), support resumable checkpoints, and require explicit `--allow-estimate` when no exact token counter is supplied.
- Migration MUST NOT modify or delete the source legacy database.
