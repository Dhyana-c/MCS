"""Contract tests for source provenance, query attention and offline graph quality."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from bench.multihop_rag.data import Evidence, MultiHopQuery
from bench.multihop_rag.graph_metrics import score
from bench.multihop_rag.graph_quality import connected, quality
from mcs import Graph, RequestBudget, create_agent
from mcs.core import provenance
from mcs_agent.focus import QueryState, Record
from mcs_agent.trace import ChatTrace
from tests.graph_helpers import action, company, counter, provider


@pytest.fixture
def g():
    mem = Graph(":memory:")
    try:
        yield mem
    finally:
        mem.shutdown()


def test_embedded_id_cannot_supply_a_citation(g):
    empty = dict(entities=[], facts=[], events=[])
    other = g.ingest("target", doc="second", data=empty)["source"]
    body = f"intro\n[id:{other}] second/0 target"
    source = g.ingest(body, doc="first", data=empty)["source"]
    with provenance.capture() as observed:
        view = g.read_source(source)
    assert observed.ids == [source]
    t = ChatTrace("test", "test")
    t.observations = {"R1": dict(tool="read_source", spans=observed.spans)}
    t.evidence = {"R1": view}
    q = MultiHopQuery(
        "test", "yes", "inference_query", [Evidence("second", url="second", fact="target")]
    )
    report = score(g, q, "Yes [R1]", t)
    assert report["ranked"] == ["first"]
    assert report["cited_recall"] == 0
    assert report["citation_disagreement"]
    assert report["read_docs"] == ["first"] and report["shown_docs"] == []
    t.source_flow = [dict(action="shown", ref="R1", chars=len(view))]
    assert score(g, q, "Yes [R1]", t)["shown_docs"] == ["first"]
    observed.spans[0]["digest"] = "bad"
    assert not score(g, q, "Yes [R1]", t)["ranked"]


def test_capture_concurrent_and_versioned(g):
    g.writer.ask = lambda *args: dict(entities=[], facts=[], events=[])
    chunks = g.ingest_document("abcdefgh", "article", version="new", chunk_chars=4)

    def read(row):
        with provenance.capture() as result:
            text = g.read_source(row["source"], scope="document", start=2)
            assert text.endswith("cdefgh")
        assert result.ids == [row["source"]]
        assert result.spans[0]["version"] == "new"
        return result, text

    with ThreadPoolExecutor(2) as pool:
        items = list(pool.map(read, chunks))
    observed, text = items[1]
    t = ChatTrace("test", "test")
    t.observations = {"R2": dict(tool="read_source", spans=observed.spans)}
    t.evidence = {"R2": text}
    q = MultiHopQuery("test", "yes", "comparison_query")
    assert score(g, q, "ok", t)["ranked"][0].startswith("article#mcs-version=")
    state = QueryState()
    state.records["R2"] = Record("topic", "read_source", text, observation=observed)
    assert state.restore({"ref": "R2"}, g.verify_source).endswith("cdefgh")
    observed.spans[0]["version"] = "stale"
    state.cache["stale"] = "R2"
    assert state.restore({"ref": "R2"}, g.verify_source).startswith("[error]")
    assert not state.cache
    assert not score(g, q, "ok", t)["ranked"]


def test_review_retains_separate_sources_and_only_admitted_projection_counts():
    state = QueryState()
    for i in range(7):
        key = f"R{i}"
        rec = Record(str(i % 2), "read_source request", f"view {i}")
        rec.observation = provenance.Observation(spans=[dict(document=str(i), version=None)])
        state.records[key] = rec
        state.cache[str(i)] = key
    state.keep["R3"] = None
    state.prepare_review()
    assert len(state.reviewing) == 7 and state.reviewing[0] == "R3"
    state.project(10000)
    assert not state.flow
    state.project(0)
    state.admitted(0)
    assert not state.flow
    state.project(10000)
    state.admitted(1)
    state.project(0)
    state.admitted(2)
    assert len([x for x in state.flow if x["action"] == "left"]) == 7


def test_source_hints_are_not_evidence(tmp_path):
    responses = []
    requests = []

    def answer(req):
        requests.append(req)
        return responses.pop(0)

    traces = []
    agent = create_agent(
        str(tmp_path / "g.db"),
        llm=provider(answer),
        budget=RequestBudget(counter=counter),
        on_trace=traces.append,
        evidence_guidance=True,
    )
    try:
        text, data = company(1)
        result = agent.memory.ingest(text, doc="company", data=data)
        source = result["source"]
        responses.extend(
            [
                action("search", query="公司甲", kind="entity"),
                action("read_source", node_id=source),
                {"content": "OK [R2]"},
            ]
        )
        assert agent.chat("公司甲") == "OK [R2]"
        assert source in requests[1]["messages"][-1]["content"]
        assert "unread_sources" in requests[1]["messages"][-1]["content"]
        trace = traces[0]
        assert not trace.observations["R1"]["spans"]
        assert trace.observations["R2"]["spans"][0]["source"] == source
        assert [x["action"] for x in trace.source_flow] == ["candidates", "read", "shown", "cited"]
        assert list(trace.evidence) == ["R2"]
        assert trace.ranked_evidence == ["company"]
    finally:
        agent.memory.shutdown()


def test_quality_is_independent_of_answers(g):
    text, data = company(1)
    g.ingest(text, doc="company", data=data)
    q = MultiHopQuery(
        "test",
        "ignored",
        "inference_query",
        [
            Evidence("company", url="company", fact=f["quote"])
            for f in (data["facts"][0], data["events"][0])
        ],
    )
    report = quality(g.store.db, [q, MultiHopQuery("?", "no", "null_query")])
    assert report["summary"]["all"]["linked"] == 1
    assert report["summary"]["all"]["n"] == 1
    assert report["summary"]["all"]["events"] == 1
    assert report["missing_participant_in_chunk"] == {"fact": 0, "event": 0}
    assert connected([{1}, {2}, {1, 2}])
    assert not connected([{1}, {2}])
    assert not connected([{1}, set()])


def test_plugin_read_source_keeps_chunk_coordinates_across_worker():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from mcs_agent.memory import MemoryStore

    backend = Mock()
    sources = [dict(doc_id="company", chunk_id=str(i)) for i in range(2)]
    backend.store.get_node.return_value = SimpleNamespace(
        name="company", content="factory", extensions={"source_tracking": {"sources": sources}}
    )
    backend.store.conn.execute.return_value.fetchone.side_effect = [
        ("x" * 1800,),
        ("[id:fake] text",),
    ]
    store = MemoryStore(lambda: backend)
    try:
        assert store.source_candidates(["real"], "factory", "")[0]["source"] == "real"
        with provenance.capture() as obs:
            text = store.read_source("real")
        assert obs.ids == ["real", "real"]
        assert [s["chunk"] for s in obs.spans] == ["0", "1"]
        assert [text[s["offset"] : s["offset"] + s["end"]] for s in obs.spans] == [
            "x" * 1500,
            "[id:fake] text",
        ]
    finally:
        store.shutdown()


def test_replay_ranks_only_candidates_and_only_pins_reads(g):
    from bench.multihop_rag.replay_sources import paired, replay

    data = dict(entities=[], facts=[], events=[])
    ids = [
        g.ingest(text, doc=key, data=data)["source"]
        for key, text in [
            ("first", "other topic"),
            ("second", "rare term"),
            ("unseen", "rare term"),
        ]
    ]
    row = dict(
        question="rare term",
        ranked_docs=["first", "second"],
        observations={"R1": dict(tool="search", ids=ids[:2], spans=[])},
        evidence={"R1": "[id:fake]"},
    )
    assert replay(g.store.db, row) == ["second", "first"]
    row["observations"]["R2"] = dict(tool="read_source", ids=ids[:1], spans=[dict(source=ids[0])])
    row["evidence"]["R2"] = "original"
    assert replay(g.store.db, row) == ["first", "second"]
    old = dict(gold=["second"], type="comparison_query", ranked=["first"])
    new = dict(old, ranked=["first", "second"])
    assert paired([(old, new)], "ranked", "ranked")["all_hit"]["ci95"] == [1, 1]
