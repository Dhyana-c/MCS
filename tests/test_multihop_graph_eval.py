import json
from unittest.mock import Mock

import pytest

from bench.multihop_rag.data import Evidence, MultiHopDoc, MultiHopQuery
from bench.multihop_rag.graph_eval import select
from bench.multihop_rag.graph_metrics import score, snapshot
from mcs import Graph
from mcs_agent.trace import ChatTrace
from tests.graph_helpers import company


@pytest.fixture
def graph(tmp_path):
    graph = Graph(tmp_path / "graph.db")
    yield graph
    graph.shutdown()


def test_support_selection():
    docs = [MultiHopDoc(i, i, url=i) for i in "abcd"]
    q = MultiHopQuery(
        "question", "a", "comparison_query", [Evidence(i, url=i, fact=i) for i in "bd"]
    )
    assert select(docs, [q], [q.query_id], 1) == ([docs[0], docs[1], docs[3]], [q])
    with pytest.raises(ValueError):
        select(docs[:3], [q], [q.query_id], 0)
    q.evidence_list.pop()
    with pytest.raises(ValueError):
        select(docs, [q], [q.query_id], 0)


def test_metrics_require_cited_original(graph):
    text, data = company()
    r = graph.ingest(text, doc="a", data=data)
    graph.ingest(text, doc="b", data=data, bindings=r["entities"])
    q = MultiHopQuery(
        "question",
        "Yes",
        "comparison_query",
        [Evidence(i, url=i, fact=data["facts"][0]["quote"]) for i in "ab"],
    )
    trace = ChatTrace("question", "yes")
    trace.evidence = {"R1": graph.read_source(r["source"]), "R2": f"[id:{r['source']}] preview"}
    result = score(graph, q, "Yes. [R1]", trace)
    assert result["exact"]
    assert result["gold_span_coverage"] == 1
    assert result["cited_sentence_recall"] == result["cited_recall"] == 0.5
    trace.evidence.pop("R1")
    assert score(graph, q, "Yes [R2]", trace)["cited_recall"] == 0
    trace.evidence = {"R3": graph.read_source(r["source"], scope="chunk")}
    assert score(graph, q, "Yes [R3]", trace)["cited_sentence_recall"] == 0.5
    trace.evidence["R3"] += "fabricated"
    assert score(graph, q, "Yes [R3]", trace)["cited_recall"] == 0
    trace.termination = "budget"
    assert not score(graph, q, "yes", trace)["exact"]


def test_maintenance_proofs(graph):
    text, data = company()
    r = graph.ingest(text, data=data)
    before = snapshot(graph)
    plans = graph.propose(r["entities"]["C"])
    graph.store.apply_cuts(plans)
    after = snapshot(graph)
    assert before["directed_edges"] - after["directed_edges"] == after["counts"]["cuts"] == 5
    assert after["unreachable_or_unproved"] == after["invalid_edges"] == 0
    assert before["counts"]["events"] == after["counts"]["events"] == 1


@pytest.mark.parametrize("malformed", [True, False])
def test_retry_invalid_generation_once(graph, malformed):
    text, data = company()
    invalid = json.loads(json.dumps(data))
    invalid["events"][0]["time"] = "yesterday"
    failure = json.JSONDecodeError("bad", "", 0) if malformed else invalid
    graph.writer.ask = Mock(side_effect=[failure, data])
    result = graph.ingest(text, bindings={})
    assert len(result["events"]) == 1
    assert graph.writer.ask.call_count == 2
    graph.writer.ask = Mock(return_value=invalid)
    with pytest.raises(ValueError, match="Missing event time"):
        graph.ingest(text, doc="new")
    assert graph.writer.ask.call_count == 2
    assert not graph.store.rows("SELECT id FROM documents WHERE doc='new'")


def test_resume_failed_build(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    from bench.multihop_rag import graph_eval as runner

    text, data = company()
    docs = [MultiHopDoc(i, text, url=i) for i in "ab"]
    q = MultiHopQuery(
        "question",
        "yes",
        "comparison_query",
        [Evidence(i, url=i, fact=data["facts"][0]["quote"]) for i in "ab"],
    )
    monkeypatch.setattr(runner.MultiHopDataLoader, "load", lambda self: (docs, [q]))
    path = tmp_path / "run"
    argv = ["eval", str(path), "--ids", q.query_id, "--distractors", "0"]
    monkeypatch.setattr(sys, "argv", argv)
    for name in ("MCS_API_KEY", "MCS_MODEL", "MCS_BASE_URL"):
        monkeypatch.setenv(name, "fake")
    calls = []

    def create(db, on_trace, **kwargs):
        g = Graph(db, budget=kwargs["budget"])

        def extract(_, body):
            calls.append(body[0])
            if len(calls) == 2:
                raise RuntimeError("interrupted")
            return data

        g.writer.ask = extract

        def chat(question):
            on_trace(ChatTrace(question, "Yes"))
            return "Yes"

        return SimpleNamespace(memory=g, chat=chat)

    monkeypatch.setattr(runner, "create_agent", create)
    with pytest.raises(RuntimeError, match="interrupted"):
        runner.main()
    argv.append("--resume")
    runner.main()
    report = json.loads((path / "report.json").read_text(encoding="utf8"))
    assert calls == ["a", "b", "b"]
    assert report["status"] == "complete"
    assert report["before"]["mean"]["exact"] == 1
    assert report["before"]["graph"]["counts"]["documents"] == 2
