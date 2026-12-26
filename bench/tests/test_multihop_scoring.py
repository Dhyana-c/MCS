"""Benchmark-side checks of MultiHop-RAG scoring and replay over product traces."""

import pytest

from bench.multihop_rag.data import Evidence, MultiHopQuery
from bench.multihop_rag.graph_metrics import score
from bench.multihop_rag.graph_quality import connected, quality
from bench.multihop_rag.replay_sources import paired, replay
from mcs import Graph
from mcs.core import provenance
from mcs_agent.trace import ChatTrace
from tests.graph_helpers import company


@pytest.fixture
def g():
    mem = Graph(":memory:")
    try:
        yield mem
    finally:
        mem.shutdown()


def _trace(ref, tool, spans, evidence):
    trace = ChatTrace("test", "test")
    trace.observations = {ref: dict(tool=tool, spans=spans)}
    trace.evidence = {ref: evidence}
    return trace


def test_score_ignores_ids_embedded_in_source_text(g):
    empty = dict(entities=[], facts=[], events=[])
    other = g.ingest("target", doc="second", data=empty)["source"]
    body = f"intro\n[id:{other}] second/0 target"
    source = g.ingest(body, doc="first", data=empty)["source"]
    with provenance.capture() as observed:
        view = g.read_source(source)
    trace = _trace("R1", "read_source", observed.spans, view)
    query = MultiHopQuery(
        "test", "yes", "inference_query", [Evidence("second", url="second", fact="target")]
    )
    report = score(g, query, "Yes [R1]", trace)
    assert report["ranked"] == ["first"]
    assert report["cited_recall"] == 0
    assert report["citation_disagreement"]
    assert report["read_docs"] == ["first"] and report["shown_docs"] == []
    trace.source_flow = [dict(action="shown", ref="R1", chars=len(view))]
    assert score(g, query, "Yes [R1]", trace)["shown_docs"] == ["first"]
    observed.spans[0]["digest"] = "bad"
    assert not score(g, query, "Yes [R1]", trace)["ranked"]


def test_score_uses_the_recorded_span_version(g):
    g.writer.ask = lambda *args: dict(entities=[], facts=[], events=[])
    chunks = g.ingest_document("abcdefgh", "article", version="new", chunk_chars=4)
    with provenance.capture() as observed:
        text = g.read_source(chunks[1]["source"], scope="document", start=2)
    assert text.endswith("cdefgh")
    trace = _trace("R2", "read_source", observed.spans, text)
    query = MultiHopQuery("test", "yes", "comparison_query")
    assert score(g, query, "ok", trace)["ranked"][0].startswith("article#mcs-version=")
    observed.spans[0]["version"] = "stale"
    assert not score(g, query, "ok", trace)["ranked"]


def test_quality_is_independent_of_answers(g):
    text, data = company(1)
    g.ingest(text, doc="company", data=data)
    query = MultiHopQuery(
        "test",
        "ignored",
        "inference_query",
        [
            Evidence("company", url="company", fact=f["quote"])
            for f in (data["facts"][0], data["events"][0])
        ],
    )
    report = quality(g.store.db, [query, MultiHopQuery("?", "no", "null_query")])
    assert report["summary"]["all"]["linked"] == 1
    assert report["summary"]["all"]["n"] == 1
    assert report["summary"]["all"]["events"] == 1
    assert report["missing_participant_in_chunk"] == {"fact": 0, "event": 0}
    assert connected([{1}, {2}, {1, 2}])
    assert not connected([{1}, {2}])
    assert not connected([{1}, set()])


def test_replay_ranks_only_candidates_and_only_pins_reads(g):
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
    with provenance.capture() as observed:
        original = g.read_source(ids[0])
    row["observations"]["R2"] = dict(tool="read_source", ids=ids[:1], spans=observed.spans)
    row["evidence"]["R2"] = original
    assert replay(g.store.db, row) == ["first", "second"]
    for field, value in (("digest", "bad"), ("version", "stale"), ("start", -1)):
        invalid = dict(observed.spans[0])
        invalid[field] = value
        row["observations"]["R2"]["spans"] = [invalid]
        assert replay(g.store.db, row) == ["second", "first"]
        assert row["replay_validation"] == {"schema": 1, "rejected_spans": 1}
    old = dict(gold=["second"], type="comparison_query", ranked=["first"])
    new = dict(old, ranked=["first", "second"])
    assert paired([(old, new)], "ranked", "ranked")["all_hit"]["ci95"] == [1, 1]
