"""Offline tests for one-way, source-grounded legacy migration."""

import hashlib
import json
import sqlite3

import pytest

from mcs.core.checkpoint import read, write
from mcs.core.graph import Graph
from mcs.core.migrate import migrate
from mcs.core.request_budget import BudgetError, RequestBudget
from mcs.stores.graph_store import storage_layout
from tests.graph_helpers import counter, provider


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
    db.execute(
        "INSERT INTO document_chunks VALUES('unknown','0',?,'世界不明')",
        (hashlib.sha256("世界不明".encode()).hexdigest(),),
    )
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

    report = migrate(
        source, target, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint
    )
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
    replay = migrate(
        source, target, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint
    )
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
    migrate(source, first, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint)

    with pytest.raises(ValueError, match="different target database"):
        migrate(
            source, second, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint
        )
    assert not second.exists()


def test_migration_rejects_a_graph_for_another_target(tmp_path):
    source = tmp_path / "legacy.db"
    first = tmp_path / "first.db"
    second = tmp_path / "second.db"
    _legacy(source)
    empty = json.dumps({"entities": [], "facts": [], "events": []})
    llm = provider(lambda _: {"content": empty})
    migrate(
        source,
        first,
        llm=llm,
        budget=RequestBudget(counter=counter),
        checkpoint=tmp_path / "first-checkpoint",
    )
    graph = Graph(first)
    try:
        with pytest.raises(ValueError, match="must be the target database"):
            migrate(source, second, graph=graph, checkpoint=tmp_path / "second-checkpoint")
        assert not second.exists()
    finally:
        graph.shutdown()


def test_migrate_long_chunk_and_pure_resume_preserves_counts_and_samples(tmp_path):
    source = tmp_path / "legacy_long.db"
    target = tmp_path / "native_long.db"
    checkpoint = tmp_path / "ckpt_long"
    long_text = ("第一行内容。\n" + "长段落" * 1600 + "\n") * 2  # > 9,600 chars
    db = sqlite3.connect(source)
    db.executescript(
        """
        CREATE TABLE nodes(id TEXT PRIMARY KEY, node_class TEXT, universe TEXT, extensions_json TEXT);
        CREATE TABLE edges(id TEXT PRIMARY KEY, source_id TEXT, target_id TEXT);
        CREATE TABLE document_chunks(
            doc_id TEXT, chunk_id TEXT, content_hash TEXT, content TEXT,
            PRIMARY KEY(doc_id, chunk_id));
        """
    )
    ext = {"source_tracking": {"sources": [{"doc_id": "big", "chunk_id": "0"}]}}
    db.execute("INSERT INTO nodes VALUES('e1','概念','__reality__',?)", (json.dumps(ext),))
    db.execute(
        "INSERT INTO document_chunks VALUES('big','0',?,?)",
        (hashlib.sha256(long_text.encode()).hexdigest(), long_text),
    )
    db.commit()
    db.close()

    empty = json.dumps({"entities": [], "facts": [], "events": []})
    llm = provider(lambda _: {"content": empty})
    first = migrate(
        source, target, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint
    )
    assert first["chunks_migrated"] == 1
    assert first["source_samples_verified"] == 1

    resumed = migrate(
        source, target, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint
    )
    assert resumed["chunks_migrated"] == 1
    assert resumed["chunks_replayed"] == 0
    assert resumed["source_samples_verified"] == 1


def test_migrate_skipped_only_persists_state_and_tracks_wal_hash(tmp_path):
    source = tmp_path / "legacy_skip.db"
    target = tmp_path / "native_skip.db"
    checkpoint = tmp_path / "ckpt_skip"
    db = sqlite3.connect(source)
    db.executescript(
        """
        CREATE TABLE nodes(id TEXT PRIMARY KEY, node_class TEXT, universe TEXT, extensions_json TEXT);
        CREATE TABLE edges(id TEXT PRIMARY KEY, source_id TEXT, target_id TEXT);
        CREATE TABLE document_chunks(
            doc_id TEXT, chunk_id TEXT, content_hash TEXT, content TEXT,
            PRIMARY KEY(doc_id, chunk_id));
        """
    )
    db.execute("INSERT INTO document_chunks VALUES('missing','0','x',NULL)")
    db.commit()
    db.close()
    wal = tmp_path / "legacy_skip.db-wal"
    wal.write_bytes(b"")

    empty = json.dumps({"entities": [], "facts": [], "events": []})
    llm = provider(lambda _: {"content": empty})
    report = migrate(
        source, target, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint
    )
    assert report["source_wal_sha256"] == hashlib.sha256(b"").hexdigest()
    state = read(checkpoint / "state.json")
    assert len(state["completed"]) == 1
    assert len(state["skipped"]) == 1

    wal.write_bytes(b"changed")
    with pytest.raises(ValueError, match="WAL snapshot"):
        migrate(
            source, target, llm=llm, budget=RequestBudget(counter=counter), checkpoint=checkpoint
        )


def test_cli_migrate_supports_openai_and_rejects_legacy_db_early(monkeypatch, tmp_path):
    import sys

    from mcs import __main__ as cli_mod
    from mcs_agent.llms import OpenAIAgentLLM

    source = tmp_path / "legacy.db"
    target = tmp_path / "native.db"
    _legacy(source)

    captured = {}

    def fake_migrate(src, tgt, **kwargs):
        captured.update(src=src, tgt=tgt, **kwargs)
        return {"status": "completed"}

    # Patch the name the CLI module looks up; the real migrate would call the provider.
    monkeypatch.setattr(cli_mod, "migrate", fake_migrate)
    monkeypatch.delenv("MCS_BASE_URL", raising=False)
    monkeypatch.setenv("MCS_MODEL", "gpt-test")
    monkeypatch.setenv("MCS_API_KEY", "sk-test")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "mcs",
            "migrate",
            "--source",
            str(source),
            "--target",
            str(target),
            "--provider",
            "openai",
        ],
    )
    with pytest.raises(SystemExit):
        cli_mod.main()
    assert not captured
    sys.argv.append("--allow-estimate")
    cli_mod.main()
    assert isinstance(captured["llm"], OpenAIAgentLLM)
    assert captured["llm"].base_url == "https://api.openai.com/v1"

    for action in ("query", "ingest", "evaluate"):
        arg = str(tmp_path / "x.txt") if action != "query" else "hello"
        monkeypatch.setattr(sys, "argv", ["mcs", action, arg, "--db", str(source)])
        with pytest.raises(SystemExit) as exc:
            cli_mod.main()
        assert exc.value.code == 2

    from mcs_agent import __main__ as agent_cli_mod

    for action, arg in (("query", "hello"), ("evaluate", str(tmp_path / "x.jsonl"))):
        with pytest.raises(SystemExit) as exc:
            agent_cli_mod.main([action, arg, "--db", str(source)])
        assert exc.value.code == 2


@pytest.mark.parametrize("failure", ["missing", "replaced", "rollback", "corrupt"])
def test_resume_checks_target_contents(tmp_path, failure):
    source, target = tmp_path / "old.db", tmp_path / "new.db"
    _legacy(source)
    llm = provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'})
    opts = dict(llm=llm, budget=RequestBudget(counter=counter))
    migrate(source, target, **opts)
    if failure in ("missing", "replaced"):
        target.rename(tmp_path / "backup.db")
        if failure == "replaced":
            Graph(target).shutdown()
    else:
        db = sqlite3.connect(target)
        try:
            if failure == "rollback":
                db.execute("DELETE FROM documents WHERE doc='d2'")
            else:
                db.execute("UPDATE documents SET body='wrong' WHERE doc='d2'")
            db.commit()
        finally:
            db.close()
    with pytest.raises(ValueError, match="target"):
        migrate(source, target, **opts)


def test_migration_default_strict(tmp_path):
    source = tmp_path / "old.db"
    _legacy(source)
    with pytest.raises(BudgetError):
        migrate(source, tmp_path / "new.db", llm=provider(lambda _: pytest.fail("sent")))


def test_migrate_multi_chunk_doc_strips_nav_footer(tmp_path):
    source = tmp_path / "legacy_multi.db"
    target = tmp_path / "native_multi.db"
    db = sqlite3.connect(source)
    db.executescript(
        """
        CREATE TABLE nodes(id TEXT PRIMARY KEY, node_class TEXT, universe TEXT, extensions_json TEXT);
        CREATE TABLE edges(id TEXT PRIMARY KEY, source_id TEXT, target_id TEXT);
        CREATE TABLE document_chunks(
            doc_id TEXT, chunk_id TEXT, content_hash TEXT, content TEXT,
            PRIMARY KEY(doc_id, chunk_id));
        """
    )
    for idx, body in (("0", ("chunk zero line. " * 300) + "\n[chunk 1/2]"), ("1", "chunk one content")):
        ext = {"source_tracking": {"sources": [{"doc_id": "shared", "chunk_id": idx}]}}
        db.execute(
            "INSERT INTO nodes VALUES(?,'概念','__reality__',?)",
            (f"e{idx}", json.dumps(ext)),
        )
        db.execute(
            "INSERT INTO document_chunks VALUES('shared',?, ?, ?)",
            (idx, hashlib.sha256(body.encode()).hexdigest(), body),
        )
    single_body = "literal footer text\n[chunk 1/2]"
    db.execute(
        "INSERT INTO nodes VALUES('e2','概念','__reality__',?)",
        (json.dumps({"source_tracking": {"sources": [{"doc_id": "single", "chunk_id": "0"}]}}),),
    )
    db.execute(
        "INSERT INTO document_chunks VALUES('single','0',?,?)",
        (hashlib.sha256(single_body.encode()).hexdigest(), single_body),
    )
    db.commit()
    db.close()

    llm = provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'})
    result = migrate(source, target, llm=llm, budget=RequestBudget(counter=counter))
    assert result["chunks_migrated"] == 3
    assert result["source_samples_verified"] == 3
