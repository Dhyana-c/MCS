import json
import sys
from unittest.mock import Mock

import pytest

from mcs import Graph, RequestBudget, create_agent
from mcs.core.request_budget import TooLarge, guard, request_scope
from tests.graph_helpers import action, company, counter, provider


def test_used_contract_on_bounded_agent(tmp_path):
    traces = []
    actions = []
    agent = create_agent(
        str(tmp_path / "graph.db"),
        llm=provider(lambda _: actions.pop(0)),
        budget=RequestBudget(counter=counter),
        context_budget=24000,
        on_trace=traces.append,
    )
    try:
        text, data = company(1)
        source = agent.memory.ingest(text, doc="company", data=data)["source"]
        actions.extend(
            [
                action("read_source", node_id=source),
                *([{"content": "FINISH\nOK\nUSED: [R1] [R987]"}] * 3),
            ]
        )
        assert agent.chat("公司甲") == "OK"
        trace = traces[-1]
        assert trace.used_refs == ["R1"]
        assert trace.ranked_used == trace.ranked_docs == ["company"]
        assert source in trace.evidence["R1"]
    finally:
        agent.memory.shutdown()


def test_scoped_repair_checkpoint_and_budget(tmp_path):
    g = Graph(
        tmp_path / "graph.db", budget=RequestBudget(counter=lambda p: 10, output=10, total=20)
    )
    try:
        text, data = company(1)
        data["facts"][0]["refs"] = []
        one = g.ingest(text, doc="first", data=data)["source"]
        g.writer.resolve = Mock(return_value=({}, {}))
        two = g.ingest(text, doc="second", data=data)["source"]

        def respond(*args):
            guard({})
            return {"links": {"p0": []}}

        g.writer.ask = Mock(side_effect=respond)
        with request_scope(g.budget) as ledger:
            stats = g.repair_pending([one], workers=2, checkpoint=tmp_path)
            assert stats["pending_after"] == 1 and ledger.spent == 20
            with pytest.raises(TooLarge):
                g.repair_pending(two, workers=2)
        with pytest.raises(ValueError, match="scope"):
            g.repair_pending(two, checkpoint=tmp_path)
    finally:
        g.shutdown()


def test_directory_cli_uses_product_pipeline(tmp_path, monkeypatch, capsys):
    import mcs.__main__ as cli

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    text, data = company(1)
    data["facts"][0]["refs"] = []
    (corpus / "a.md").write_text(text, encoding="utf8")
    db = tmp_path / "graph.db"
    agent = create_agent(
        str(db),
        llm=provider(lambda _: {"content": json.dumps(data)}),
        budget=RequestBudget(strict=False),
    )
    agent.memory.writer.ask = Mock(side_effect=[data, {"links": {"p0": []}}])
    monkeypatch.setattr(cli, "create_agent", lambda *a, **kw: agent)
    monkeypatch.setenv("MCS_API_KEY", "mock")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "mcs",
            "ingest",
            str(corpus),
            "--model",
            "test",
            "--db",
            str(db),
            "--checkpoint",
            str(tmp_path / "jobs"),
            "--repair-pending",
            "--allow-estimate",
            "--workers",
            "2",
        ],
    )
    cli.main()
    output = capsys.readouterr().out
    assert '"pending_before": 1' in output and agent.memory.writer.ask.call_count == 2


def test_plugin_pipeline_keeps_document_context(monkeypatch):
    from mcs_agent.memory import MemoryStore

    old = Mock()
    monkeypatch.setattr("mcs_agent.memory.format_ingest_status", lambda ctx: "ok")
    store = MemoryStore(lambda: old)
    try:
        state = store.ingest_documents([("article", "abcde")], chunk_chars=3)
        assert state["processed_chunks"] == 2
        assert [call.kwargs["chunk_id"] for call in old.ingest.call_args_list] == ["0", "1"]
        assert all(call.kwargs["doc_id"] == "article" for call in old.ingest.call_args_list)
        old.store.get_node.return_value = Mock(
            extensions={"source_tracking": {"sources": [{"doc_id": "article"}]}}, content="abc"
        )
        old.store.get_node.return_value.name = "abc"
        assert store.rank_sources("abc", ["node"], ["node"]) == (["article"], ["article"])
    finally:
        store.shutdown()


def test_plugin_backfill_requires_matching_hash_and_never_overwrites():
    import hashlib
    import sqlite3
    from types import SimpleNamespace

    from mcs.plugins.preprocess.source_tracking import IdempotencyCheckPlugin

    plugin = IdempotencyCheckPlugin()
    conn = sqlite3.connect(":memory:")
    plugin.storage = SimpleNamespace(conn=conn)
    try:
        conn.execute("CREATE TABLE document_chunks(doc_id,chunk_id,content_hash,content)")
        conn.execute(
            "INSERT INTO document_chunks VALUES('d','0',?,NULL)",
            (hashlib.sha256(b"original").hexdigest(),),
        )
        assert plugin.restore_sources([("d", "0", "wrong")]) == 0
        assert plugin.restore_sources([("d", "0", "original")]) == 1
        assert plugin.restore_sources([("d", "0", "original")]) == 0
    finally:
        conn.close()
