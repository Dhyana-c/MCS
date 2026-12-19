"""Offline tests for one-way, source-grounded legacy migration."""

import hashlib
import json
import sqlite3

import pytest

from mcs.core.checkpoint import read, write
from mcs.core.graph import Graph
from mcs.core.migrate import migrate
from mcs.stores.graph_store import storage_layout
from tests.graph_helpers import provider


def _legacy(path):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE nodes(id TEXT PRIMARY KEY, node_class TEXT, universe TEXT, extensions_json TEXT);
        CREATE TABLE edges(id TEXT PRIMARY KEY, source_id TEXT, target_id TEXT);
        CREATE TABLE document_chunks(
            doc_id TEXT, chunk_id TEXT, content_hash TEXT, content TEXT,
            PRIMARY KEY(doc_id, chunk_id));
        """
    )
    rows = [
        ("e1", "概念", "__reality__", "d1", "0"),
        ("e2", "概念", "novel", "d2", "0"),
    ]
    for node, kind, universe, doc, chunk in rows:
        ext = {"source_tracking": {"sources": [{"doc_id": doc, "chunk_id": chunk}]}}
        db.execute(
            "INSERT INTO nodes(id,node_class,universe,extensions_json) VALUES(?,?,?,?)",
            (node, kind, universe, json.dumps(ext)),
        )
    for doc, content in (("d1", "现实原文"), ("d2", "作品原文")):
        db.execute(
            "INSERT INTO document_chunks VALUES(?,?,?,?)",
            (doc, "0", hashlib.sha256(content.encode()).hexdigest(), content),
        )
    db.execute("INSERT INTO document_chunks VALUES('bad','0','wrong','哈希不符')")
    db.execute("INSERT INTO document_chunks VALUES('unknown','0',?,'世界不明')", (hashlib.sha256("世界不明".encode()).hexdigest(),))
    db.execute("INSERT INTO document_chunks VALUES('missing','0','x',NULL)")
    db.commit()
    db.close()


def test_migrate_is_read_only_validated_and_replayable(tmp_path):
    source = tmp_path / "legacy.db"
    target = tmp_path / "native.db"
    checkpoint = tmp_path / "checkpoint"
    _legacy(source)
    before = source.read_bytes()
    empty = json.dumps({"entities": [], "facts": [], "events": []})
    llm = provider(lambda _: {"content": empty})

    report = migrate(source, target, llm=llm, checkpoint=checkpoint)
    assert source.read_bytes() == before
    assert report["chunks_migrated"] == 2
    assert report["source_samples_verified"] == 2
    assert {tuple(item["reasons"]) for item in report["chunks_skipped"]} == {
        ("content_hash_mismatch", "ambiguous_universe"),
        ("ambiguous_universe",),
        ("missing_content", "ambiguous_universe"),
    }
    db = sqlite3.connect(target)
    try:
        assert db.execute("SELECT doc,universe FROM documents ORDER BY doc").fetchall() == [
            ("d1", "__reality__"),
            ("d2", "novel"),
        ]
        assert db.execute("SELECT count(*) FROM nodes").fetchone()[0] == 0
    finally:
        db.close()

    # Simulate a crash after two commits but before their checkpoint updates.
    state_path = checkpoint / "state.json"
    state = read(state_path)
    state["completed"] = []
    state["migrated"] = 0
    write(state_path, state)
    replay = migrate(source, target, llm=llm, checkpoint=checkpoint)
    assert replay["chunks_migrated"] == 0
    assert replay["chunks_replayed"] == 2
    assert source.read_bytes() == before
    assert storage_layout(target) == "graph"


def test_migration_checkpoint_rejects_a_different_target(tmp_path):
    source = tmp_path / "legacy.db"
    first = tmp_path / "first.db"
    second = tmp_path / "second.db"
    checkpoint = tmp_path / "checkpoint"
    _legacy(source)
    empty = json.dumps({"entities": [], "facts": [], "events": []})
    llm = provider(lambda _: {"content": empty})
    migrate(source, first, llm=llm, checkpoint=checkpoint)

    with pytest.raises(ValueError, match="different target database"):
        migrate(source, second, llm=llm, checkpoint=checkpoint)
    assert not second.exists()


def test_migration_rejects_a_graph_for_another_target(tmp_path):
    source = tmp_path / "legacy.db"
    first = tmp_path / "first.db"
    second = tmp_path / "second.db"
    _legacy(source)
    empty = json.dumps({"entities": [], "facts": [], "events": []})
    llm = provider(lambda _: {"content": empty})
    migrate(source, first, llm=llm, checkpoint=tmp_path / "first-checkpoint")
    graph = Graph(first)
    try:
        with pytest.raises(ValueError, match="must be the target database"):
            migrate(source, second, graph=graph, checkpoint=tmp_path / "second-checkpoint")
        assert not second.exists()
    finally:
        graph.shutdown()
