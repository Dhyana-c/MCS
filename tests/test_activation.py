from types import SimpleNamespace

import pytest

from mcs import Graph, RequestBudget
from mcs.core import activation, provenance
from mcs_agent import create_agent
from mcs_agent.host_session import HostSessionManager
from tests.graph_helpers import action, company, counter, provider


def test_final_citations_only_once_and_decay(tmp_path, monkeypatch):
    now = 1000
    monkeypatch.setattr(activation, "time", SimpleNamespace(time=lambda: now))
    responses = []
    agent = create_agent(
        str(tmp_path / "test.db"),
        llm=provider(
            lambda _: responses.pop(0) if responses else {"content": "公司甲 [R1] [R2] [R3]"}
        ),
        budget=RequestBudget(counter=counter),
    )
    g = agent.memory
    try:
        doc, data = company()
        result = g.ingest(doc, data=data)
        center = result["entities"]["C"]
        fact = result["facts"][1]
        responses.extend(
            [
                action("search", query="员工0"),
                action("read_source", node_id=fact, scope="quote"),
                action("read_source", node_id=fact, scope="context"),
                action("read_source", node_id=result["facts"][3], scope="quote"),
            ]
        )
        assert agent.chat("员工0属于哪家公司？") == "公司甲 [R1] [R2] [R3]"
        assert activation.hot_neighbors(g.store, center) == {fact: 1.0}
        now += activation.HALF_LIFE_SECONDS
        assert activation.hot_neighbors(g.store, center) == {fact: 0.5}
        now += 1
        assert not activation.hot_neighbors(g.store, center)
        activation.reinforce(g.store, [fact])
        assert activation.hot_neighbors(g.store, center)[fact] == pytest.approx(1.5)
    finally:
        g.shutdown()


def test_no_credit_for_unseen_quote_ambiguous_source_or_event():
    g = Graph(":memory:")
    try:
        doc, data = company()
        result = g.ingest(doc, data=data)
        fact = result["facts"][1]
        with provenance.capture() as partial:
            g.read_source(fact, scope="quote", start=1)
        with provenance.capture() as source:
            g.read_source(result["source"], scope="chunk")
        with provenance.capture() as event:
            g.read_source(result["events"][0], scope="quote")
        with provenance.capture() as corrupt:
            g.read_source(fact, scope="quote")
        corrupt.spans[0]["digest"] = "invalid"
        g.reinforce_citations([partial, source, event, corrupt])
        assert not g.store.rows("SELECT * FROM memory_activation")
    finally:
        g.shutdown()


def test_legacy_readonly_and_stateless_evaluation(tmp_path):
    path = tmp_path / "before.db"
    g = Graph(path)
    try:
        doc, data = company()
        result = g.ingest(doc, data=data)
        center = result["entities"]["C"]
        fact = result["facts"][1]
        with g.store.write() as db:
            db.execute("DROP TABLE memory_activation")
    finally:
        g.shutdown()
    g = Graph(path, readonly=True)
    try:
        with provenance.capture() as obs:
            assert fact in g.associate(center)
        assert not obs.heat and not g.store.has_table("memory_activation")
    finally:
        g.shutdown()
    agent = create_agent(
        str(path),
        llm=provider(lambda _: None),
        citation_memory=False,
        budget=RequestBudget(counter=counter),
    )
    g = agent.memory
    try:
        activation.reinforce(g.store, [fact])
        with provenance.capture() as obs:
            assert fact in g.associate(center)
        assert not obs.heat
        with provenance.capture() as cited:
            g.read_source(fact, scope="quote")
        g.reinforce_citations([cited])
        assert g.store.rows("SELECT strength FROM memory_activation")[0][0] == 1
    finally:
        g.shutdown()


def test_cold_match_beats_hot_and_every_group_is_recoverable(tmp_path):
    path = tmp_path / "memory.db"
    g = Graph(path)
    try:
        doc, data = company(80)
        result = g.ingest(doc, data=data)
        center = result["entities"]["C"]
        original = g.associate(center).splitlines()
        hot = g.store.outgoing(center, -1)[-1]["id"]
        cold = result["facts"][159] if "员工79属于" not in original[-1] else result["facts"][157]
        query = "员工79" if cold == result["facts"][159] else "员工78"
        with provenance.capture() as cited:
            g.read_source(hot, scope="quote")
        g.reinforce_citations([cited])
    finally:
        g.shutdown()
    g = Graph(path, readonly=True)
    try:
        assert g.associate(center).splitlines() == original
        mgr = HostSessionManager(g, max_output_bytes=2048)
        first = mgr.call_tool("associate", {"seed_id": center})
        assert hot in first["content"].splitlines()[1]
        task = mgr.call_tool("search", {"query": query})["task_id"]
        page = mgr.call_tool("associate", {"seed_id": center, "task_id": task})
        assert cold in page["content"].splitlines()[1]
        assert hot in page["content"]
        seen = []
        while True:
            lines = page["content"].splitlines()
            assert lines[0] == original[0]
            seen.extend(lines[1:])
            nxt = page["navigation"]["next_restore"]
            if not nxt:
                break
            page = mgr.call_tool("restore", {"task_id": task, **nxt})
        assert sorted(seen) == sorted(original[1:])
        g.reinforce_citations([cited])
        assert [row[0] for row in g.store.rows("SELECT strength FROM memory_activation")] == [1.0]
    finally:
        g.shutdown()
