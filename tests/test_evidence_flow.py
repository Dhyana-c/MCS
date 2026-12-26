"""Contract tests for source provenance, query attention and offline graph quality."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from mcs import Graph, RequestBudget
from mcs.core import provenance
from mcs_agent import create_agent
from mcs_agent.focus import QueryState, Record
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
    # A source ID quoted inside the text is content, not a source that was read.
    assert other in view
    assert observed.ids == [source]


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
    state = QueryState()
    state.records["R2"] = Record("topic", "read_source", text, observation=observed)
    assert state.restore({"ref": "R2"}, g.verify_source).endswith("cdefgh")
    # A span whose recorded version no longer matches is refused instead of served.
    observed.spans[0]["version"] = "stale"
    state.cache["stale"] = "R2"
    assert state.restore({"ref": "R2"}, g.verify_source).startswith("[error]")
    assert not state.cache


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
        assert source not in requests[1]["messages"][-1]["content"]
        assert '"source":"S1"' in requests[1]["messages"][-1]["content"]
        assert "unread_sources" in requests[1]["messages"][-1]["content"]
        trace = traces[0]
        assert not trace.observations["R1"]["spans"]
        assert trace.observations["R2"]["spans"][0]["source"] == source
        assert [x["action"] for x in trace.source_flow] == ["candidates", "read", "shown", "cited"]
        assert list(trace.evidence) == ["R2"]
        assert trace.ranked_evidence == ["company"]
    finally:
        agent.memory.shutdown()
