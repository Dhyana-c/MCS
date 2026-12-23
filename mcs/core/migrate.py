"""One-way, read-only migration from a legacy plugin database to native Graph."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sqlite3
from pathlib import Path

from mcs.core.checkpoint import read, write
from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs.stores.graph_store import digest, storage_layout

_SOURCE_KV = re.compile(r"(\w+)\s*=\s*(\'(?:[^\'\\]|\\.)*\'|\"(?:[^\"\\]|\\.)*\"|None|\d+)")


def _file_hash(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def _wal_path(path):
    return path.with_name(path.name + "-wal")


def _snapshot_hashes(path):
    wal = _wal_path(path)
    return _file_hash(path), (_file_hash(wal) if wal.is_file() else None)


def _read_full_chunk(native, source_id):
    parts = []
    start = 0
    while True:
        rendered = native.read_source(source_id, scope="chunk", start=start)
        header, sep, text = rendered.partition("\n")
        if not sep or " " not in header:
            raise ValueError("Unexpected chunk response during migration verification")
        meta = json.loads(header.split(" ", 1)[1])
        # Slice using exact view bounds so any chunk navigation footer is excluded
        # on every page without touching legitimate document text.
        span_len = meta["view_end"] - meta["view_start"]
        parts.append(text[:span_len])
        nxt = meta.get("next_start")
        if nxt is None:
            return "".join(parts)
        if type(nxt) is not int or nxt <= start:
            raise ValueError("Non-advancing chunk page during migration verification")
        start = nxt


def _sources(value):
    """Read current JSON sources and the historical Source(...) representation."""
    if isinstance(value, dict):
        yield value
    elif isinstance(value, str):
        fields = {}
        for match in _SOURCE_KV.finditer(value):
            try:
                fields[match.group(1)] = ast.literal_eval(match.group(2))
            except (ValueError, SyntaxError):
                pass
        if fields:
            yield fields
    elif isinstance(value, list):
        for item in value:
            yield from _sources(item)


def _universe_map(db):
    result = {}
    nodes = 0
    for universe, raw in db.execute("SELECT universe,extensions_json FROM nodes"):
        nodes += 1
        try:
            extensions = json.loads(raw or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        tracking = extensions.get("source_tracking", {}) if isinstance(extensions, dict) else {}
        for source in _sources(tracking.get("sources", [])):
            doc, chunk = source.get("doc_id"), source.get("chunk_id")
            if doc and chunk is not None and universe:
                result.setdefault((doc, str(chunk)), set()).add(universe)
    return result, nodes


def _chunk_rows(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(document_chunks)")}
    if not {"doc_id", "chunk_id", "content_hash"} <= columns:
        raise ValueError("Legacy document_chunks schema is incomplete")
    content = "content" if "content" in columns else "NULL"
    return list(
        db.execute(
            f"SELECT doc_id,chunk_id,content_hash,{content} FROM document_chunks "
            "ORDER BY doc_id,chunk_id"
        )
    )


def migrate(
    source,
    target,
    *,
    graph=None,
    llm=None,
    embedding=None,
    budget=None,
    checkpoint=None,
    progress=None,
):
    """Rebuild native semantics from verified original chunks, never from old edges.

    The source (and any accompanying ``-wal`` file) is opened read-only and hashed
    before and after. Extraction failures abort with a checkpoint; deterministic
    source-validation failures are reported and skipped. The caller must close a
    supplied ``graph``.
    """
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target:
        raise ValueError("Migration target must differ from source")
    if storage_layout(source) != "plugin":
        raise ValueError("Source must be an existing legacy plugin database")
    if target.exists() and storage_layout(target) not in (None, "graph"):
        raise ValueError("Target is not a native Graph database")
    checkpoint = (
        Path(checkpoint).resolve()
        if checkpoint
        else target.with_suffix(target.suffix + ".migration")
    )
    state_path = checkpoint / "state.json"
    report_path = checkpoint / "report.json"
    checkpoint.mkdir(parents=True, exist_ok=True)
    source_hash, source_wal_hash = _snapshot_hashes(source)
    if target.exists() and target.stat().st_size and not state_path.exists():
        raise ValueError(
            "Refusing to merge into an existing Graph without its migration checkpoint"
        )
    state = read(state_path) if state_path.exists() else {}
    if state and (state.get("source") != str(source) or state.get("source_hash") != source_hash):
        raise ValueError("Migration checkpoint belongs to a different source snapshot")
    if state and state.get("target") != str(target):
        raise ValueError("Migration checkpoint belongs to a different target database")
    if state and state.get("source_wal_hash") != source_wal_hash:
        raise ValueError("Migration checkpoint belongs to a different source WAL snapshot")
    if state.get("database_id") and (not target.exists() or not target.stat().st_size):
        raise ValueError("Migration target is missing or empty")
    database_id = state.get("database_id")
    completed = set(state.get("completed", []))
    skipped = list(state.get("skipped", []))
    migrated = state.get("migrated", 0)
    replayed = state.get("replayed", 0)
    state = {
        "schema": 2,
        "database_id": database_id,
        "source": str(source),
        "source_hash": source_hash,
        "source_wal_hash": source_wal_hash,
        "target": str(target),
        "completed": sorted(completed),
        "skipped": skipped,
        "migrated": migrated,
        "replayed": replayed,
    }
    write(state_path, state)
    owns = graph is None
    native = graph or Graph(
        target,
        llm=llm,
        embedding=embedding,
        budget=budget or RequestBudget(),
    )
    samples = []
    try:
        database_path = native.store.rows("PRAGMA database_list")[0][2]
        if not database_path or Path(database_path).resolve() != target:
            raise ValueError("Migration graph must be the target database")
        with native.store.write() as target_db:
            target_db.execute(
                "CREATE TABLE IF NOT EXISTS migration_identity("
                "singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL)"
            )
            identity = target_db.execute("SELECT id FROM migration_identity").fetchone()
            if database_id and (not identity or identity[0] != database_id):
                raise ValueError("Migration target database identity changed")
            if not identity:
                target_db.execute(
                    "INSERT INTO migration_identity VALUES(1,lower(hex(randomblob(16))))"
                )
            state["database_id"] = target_db.execute(
                "SELECT id FROM migration_identity"
            ).fetchone()[0]
        uri = source.as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True)
        try:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise ValueError("Legacy SQLite integrity check failed: " + integrity)
            universes, legacy_nodes = _universe_map(db)
            rows = _chunk_rows(db)
            # Checkpoint progress is only a hint. Verify against the read-only
            # snapshot before any paid work, including for pre-identity checkpoints.
            verified = {}
            pending = []
            checked_skips = []
            for doc, chunk, expected, content in rows:
                key = digest(doc, chunk, expected)
                reasons = []
                if not isinstance(content, str) or not content.strip():
                    reasons.append("missing_content")
                elif hashlib.sha256(content.encode()).hexdigest() != expected:
                    reasons.append("content_hash_mismatch")
                owners = universes.get((doc, str(chunk)), set())
                if len(owners) != 1:
                    reasons.append("ambiguous_universe")
                if reasons:
                    checked_skips.append({"doc": doc, "chunk": chunk, "reasons": reasons})
                    continue
                universe = next(iter(owners))
                if key not in completed:
                    pending.append((key, doc, chunk, content, universe))
                    continue
                found = native.store.rows(
                    """SELECT id,hash,body FROM documents
                    WHERE universe=? AND doc=? AND chunk=?
                    AND NOT EXISTS (SELECT 1 FROM unextracted WHERE source=documents.id)""",
                    universe,
                    doc,
                    str(chunk),
                )
                if not found or found[0][1] != expected or found[0][2] != content:
                    raise ValueError("Migration target missing or changed completed chunk")
                verified[key] = found[0][0]
                if len(samples) < 10:
                    samples.append((found[0][0], content))
            if len(verified) != migrated + replayed:
                raise ValueError("Migration target counts disagree with checkpoint")
            skipped = checked_skips
            completed = {digest(doc, chunk, expected) for doc, chunk, expected, _ in rows}
            completed.difference_update(item[0] for item in pending)
            state.update(completed=sorted(completed), skipped=skipped)
            write(state_path, state)
            for key, doc, chunk, content, universe in pending:
                result = native.ingest(content, doc=doc, chunk=str(chunk), universe=universe)
                if result.get("duplicate"):
                    replayed += 1
                else:
                    migrated += 1
                verified[key] = result["source"]
                if len(samples) < 10:
                    samples.append((result["source"], content))
                completed.add(key)
                state.update(
                    completed=sorted(completed),
                    skipped=skipped,
                    migrated=migrated,
                    replayed=replayed,
                )
                write(state_path, state)
                if progress:
                    progress({"doc": doc, "chunk": chunk, "universe": universe})
        finally:
            db.close()
        if (
            len(verified) + len(skipped) != len(rows)
            or len(set(verified.values())) != migrated + replayed
        ):
            raise ValueError("Migration target coverage mismatch")
        for source_id, content in samples:
            if _read_full_chunk(native, source_id) != content:
                raise ValueError("Migrated source sampling failed")
        target_integrity = native.store.rows("PRAGMA integrity_check")[0][0]
        if target_integrity != "ok" or native.store.rows("PRAGMA foreign_key_check"):
            raise ValueError("Migrated Graph integrity check failed")
        after_hash, after_wal_hash = _snapshot_hashes(source)
        if after_hash != source_hash or after_wal_hash != source_wal_hash:
            raise ValueError("Legacy source bytes changed during migration")
        report = {
            "schema": 1,
            "status": "completed",
            "source": str(source),
            "source_sha256": source_hash,
            "source_wal_sha256": source_wal_hash,
            "source_unchanged": True,
            "target": str(target),
            "legacy_nodes_not_converted": legacy_nodes,
            "chunks_migrated": migrated,
            "chunks_replayed": replayed,
            "chunks_skipped": skipped,
            "source_samples_verified": len(samples),
            "target_integrity": target_integrity,
            "chunks_verified": len(verified),
            "derived_data_rebuilt": ["concepts", "relations", "events"]
            + (["vectors"] if native.index.encoder else []),
        }
        write(report_path, report)
        return report
    finally:
        if owns:
            native.shutdown()
