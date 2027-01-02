import json
from unittest.mock import Mock

import pytest

from mcs import Graph, RequestBudget
from mcs.core.audit import replay
from mcs_agent import create_agent
from tests.graph_helpers import action, company, counter, provider


@pytest.fixture
def g(tmp_path):
    graph = Graph(tmp_path / "graph.db")
    graph.writer.ask = Mock(
        return_value={"approved": True, "reason": "original confirms correction"}
    )
    yield graph
    graph.shutdown()


def test_document_positions_versions_and_partial_resume(g, monkeypatch):
    text = "甲乙丙丁戊己庚辛"
    monkeypatch.setattr(g.writer, "resolve", lambda *args: ({}, {}))
    g.writer.ask.return_value = {"entities": [], "facts": [], "events": []}
    results = g.ingest_document(text, "名", chunk_chars=4)
    key = results[1]["source"]
    record = g.evidence(key)[0]
    assert record["start"] == 4 and record["end"] == 8
    assert "丙丁戊己庚辛" in g.read_source(key, scope="context", before=2)
    assert text in g.read_source(key, scope="document")
    with pytest.raises(ValueError):
        g.ingest_document(text[:4], "名", chunk_chars=4)
    assert g.ingest_document(text, "名", chunk_chars=4)[0]["duplicate"]
    new = g.ingest_document(text[:4], "名", chunk_chars=4, version="second")
    assert g.evidence(new[0]["source"])[0]["version"] == "second"
    assert text in g.read_source(key, scope="document")


def test_correction_restores_paths_and_undo(g):
    text, data = company()
    data["facts"][1]["text"] = "员工0不属于公司甲"
    r = g.ingest(text, data=data)
    key = r["facts"][1]
    src = r["entities"]["C"]
    g.store.apply_cuts(g.propose(src))
    original = len(g.store.outgoing(src))
    change = g.revisions.propose(
        key, "correct", {"text": "员工0属于公司甲"}, [r["source"]], "否定词有误"
    )
    assert g.revisions.review(change) == "applied"
    assert "不属于" not in g.associate(key)
    assert len(g.store.outgoing(src)) > original
    assert "否定词" in g.read_source(key, scope="lineage")
    assert g.revisions.review(change) == "applied"
    g.revisions.undo(change)
    assert "不属于" in g.associate(key)
    assert len(g.store.outgoing(src)) == original
    assert g.revisions.history(key)[0]["status"] == "undone"


def test_event_replaced_keeps_audit(g):
    text, data = company()
    # The source itself states a superseded date and its correction.
    text = text.replace("2024年1月", "2023年1月（后更正为2024年1月）")
    data["events"][0].update(
        quote="员工0于2023年1月（后更正为2024年1月）加入公司甲", time="2023年1月", date="2023-01"
    )
    r = g.ingest(text, data=data)
    old = r["events"][0]
    change = g.revisions.propose(
        old, "correct", {"time": "2024年1月", "date": "2024-01"}, [r["source"]], "原抽取取了作废的日期"
    )
    g.revisions.review(change)
    new = g.store.rows("SELECT id FROM active_events")[0][0]
    assert new != old and len(g.store.rows("SELECT * FROM events")) == 2
    assert old not in g.search("加入", kind="event", mode="keyword")
    assert new in g.timeline(start="2024-01-01")
    assert old not in g.events_for(r["entities"]["C"])
    assert g.evidence(old) == g.evidence(new)
    g.revisions.undo(change)
    assert old in g.events_for(r["entities"]["C"])
    assert new not in g.timeline()


def test_event_correction_cannot_drop_a_dated_anchor(g):
    text, data = company()
    text = text.replace("2024年1月", "2023年1月（后更正为2024年1月）")
    data["events"][0].update(
        quote="员工0于2023年1月（后更正为2024年1月）加入公司甲", time="2023年1月", date="2023-01"
    )
    r = g.ingest(text, data=data)
    with pytest.raises(ValueError, match="restate date"):
        g.revisions.propose(r["events"][0], "correct", {"time": "2024年1月"}, [r["source"]], "漏了 date")


def test_rejected_or_stale_proposals(g):
    r = g.ingest(company()[0], data=company()[1])
    key = r["facts"][0]

    def propose(text):
        return g.revisions.propose(key, "correct", {"text": text}, [r["source"]], "conflict")

    with pytest.raises(ValueError):
        g.revisions.propose(key, "correct", {"text": "abc"}, ["Sbad"], "invalid")
    a, b = propose("first"), propose("second")
    assert propose("first") == a
    g.writer.ask.return_value = {"approved": False, "reason": "conflict"}
    assert g.revisions.review(a) == "rejected"
    g.writer.ask.return_value = {"approved": True, "reason": "ok"}
    c = propose("third")
    g.revisions.review(c)
    with pytest.raises(ValueError, match="Stale"):
        g.revisions.review(b)
    assert g.store.node(key)["content"] == "third"


def test_entity_merge_split_and_rollback(g):
    text, data = company(1)
    a = g.ingest(text, data=data, doc="a")
    b = g.ingest(text, data=data, doc="b", bindings={})
    left, right = a["entities"]["0"], b["entities"]["0"]
    sources = [a["source"], b["source"]]
    merge = g.revisions.propose(left, "merge", {"other": right}, sources, "同一人")
    g.revisions.review(merge)
    assert len(g.evidence(left)) == 2
    assert left in g.associate(b["facts"][1])
    split = g.revisions.propose(
        left, "split", {"name": "员工0", "sources": [b["source"]]}, sources, "不同人"
    )
    g.revisions.review(split)
    assert len(g.evidence(left)) == 1
    assert left not in g.associate(b["facts"][1])
    g.revisions.undo(split)
    g.revisions.undo(merge)
    assert right in g.associate(b["facts"][1])
    assert not g.store.rows("PRAGMA foreign_key_check")


def test_merge_and_undo_preserve_endorsements(g):
    first = g.ingest(
        "甲",
        data={
            "entities": [{"id": "a", "name": "甲", "quote": "甲"}],
            "facts": [],
            "events": [],
        },
        endorsements=[{"content": "原始档案", "doc": "档案", "chunk": "0"}],
    )
    second = g.ingest(
        "乙",
        data={
            "entities": [{"id": "b", "name": "乙", "quote": "乙"}],
            "facts": [],
            "events": [],
        },
    )
    old = first["entities"]["a"]
    new = second["entities"]["b"]
    endorsed = first["endorsement_sources"][0]
    revision = g.revisions.propose(
        new,
        "merge",
        {"other": old},
        [first["source"], second["source"]],
        "same entity",
    )
    assert g.revisions.review(revision) == "applied"
    assert g.store.rows("SELECT source FROM endorsements WHERE obj=?", old) == []
    assert [r[0] for r in g.store.rows("SELECT source FROM endorsements WHERE obj=?", new)] == [
        endorsed
    ]

    g.revisions.undo(revision)
    assert [r[0] for r in g.store.rows("SELECT source FROM endorsements WHERE obj=?", old)] == [
        endorsed
    ]
    assert g.store.rows("SELECT source FROM endorsements WHERE obj=?", new) == []


def test_agent_revises_from_live_refs_and_replays(tmp_path):
    traces = []
    log = tmp_path / "trace.db"
    responses = iter([])
    agent = create_agent(
        str(tmp_path / "memory.db"),
        llm=provider(lambda payload: next(responses)),
        budget=RequestBudget(counter=counter),
        auto_revise=True,
        trace_path=str(log),
        on_trace=traces.append,
    )
    g = agent.memory
    try:
        text, data = company()
        data["facts"][0]["text"] = "研发部不属于公司甲"
        r = g.ingest(text, data=data, bindings={})
        key = r["facts"][0]
        responses = iter(
            [
                action("read_source", node_id=key, scope="quote"),
                action(
                    "revise",
                    target=key,
                    operation="correct",
                    replacement={"text": "研发部属于公司甲"},
                    evidence=["R1"],
                    reason="多出否定",
                ),
                {"content": "研发部属于公司甲 [R1]"},
                {"content": json.dumps({"approved": True, "reason": "原文确认"})},
            ]
        )
        assert "公司甲" in agent.chat("研发部属于哪个公司？")
        assert g.store.node(key)["content"] == "研发部属于公司甲"
        assert list(traces[-1].revisions.values()) == ["applied"]
        assert g.revisions.history(key)[0]["run_id"] == traces[-1].run_id
        steps = list(replay(log, traces[-1].run_id))
        assert {"tool", "round", "writer", "answer"} <= {r["stage"] for r in steps}
    finally:
        g.shutdown()


def test_supplement_repairs_pending_without_rewriting_events(g, monkeypatch):
    text, data = company(1)
    fact = data["facts"][0]
    fact["refs"] = []
    result = g.ingest(text, data=data)
    assert result["pending"] == 1
    ids = result["entities"]
    g.writer.ask.return_value = {
        "entities": [
            {"id": ids[x], "name": name, "quote": name}
            for x, name in [("C", "公司甲"), ("D", "研发部")]
        ],
        "facts": [{**fact, "refs": [ids["D"], ids["C"]]}],
        "events": [],
    }
    monkeypatch.setattr(g.writer, "resolve", lambda data, universe, anchored: (anchored, {}))
    fixed = g.supplement(result["source"])
    assert fixed["facts"] and not g.store.rows("SELECT * FROM pending")
    assert len(g.store.rows("SELECT * FROM events")) == 1


def test_overflow_rolls_back_and_wrong_universe_rejected(g):
    text, data = company(1)
    a = g.ingest(text, data=data)
    b = g.ingest(text, data=data, universe="other", bindings={})
    fact = a["facts"][0]
    with pytest.raises(ValueError, match="Invalid endpoint"):
        g.revisions.propose(
            fact,
            "correct",
            {"text": "x", "entities": [a["entities"]["C"], b["entities"]["D"]]},
            [a["source"]],
            "test",
        )
    key = g.revisions.propose(fact, "correct", {"text": "很长" * 250}, [a["source"]], "test")
    g.view_bytes = 350
    with pytest.raises(ValueError, match="budget"):
        g.revisions.review(key)
    assert g.store.node(fact)["content"] == data["facts"][0]["text"]
    assert g.revisions.history(fact)[0]["status"] == "pending"


def test_historical_redirects_and_fact_deduplication(g):
    text, data = company(1)
    a = g.ingest(text, data=data)
    data["facts"][0]["text"] = "公司甲设有研发部"
    b = g.ingest(text, data=data, doc="b", bindings=a["entities"])
    left, right = a["facts"][0], b["facts"][0]
    key = g.revisions.propose(
        left, "merge", {"other": right}, [a["source"], b["source"]], "equivalent"
    )
    g.revisions.review(key)
    assert g.resolve_id(right) == left
    assert left in g.associate(right)
    assert len(g.evidence(right)) == 2
    g.revisions.undo(key)
    assert g.resolve_id(right) == right and len(g.evidence(right)) == 1


def test_trace_export_escapes_and_redacts(tmp_path):
    from mcs.core.audit import emit, recording
    from mcs.core.inspection import timeline

    path = tmp_path / "trace.db"
    with recording(path, "test") as key:
        emit(
            "payload",
            text="<script>attack()</script>",
            authorization="private",
            example="Bearer secret",
        )
    html = timeline(key, replay(path, key))
    assert "<script>attack()" not in html and "private" not in html and "secret" not in html
    assert "redacted" in html


def test_reject_stale_pending_revision_succeeds(g):
    text, data = company(1)
    res = g.ingest(text, data=data)
    fact_id = res["facts"][0]
    p1 = g.revisions.propose(fact_id, "correct", {"text": "v1"}, [res["source"]], "first")
    p2 = g.revisions.propose(fact_id, "correct", {"text": "v2"}, [res["source"]], "second")
    assert g.revisions.decide(p1, approved=True, reason="apply first") == "applied"
    # p2 is now stale, yet explicit rejection must still clear it from pending.
    assert g.revisions.decide(p2, approved=False, reason="superseded") == "rejected"
    assert g.revisions.history(fact_id)[0]["status"] in ("applied", "rejected")
    assert not g.store.rows("SELECT 1 FROM revisions WHERE status='pending'")
