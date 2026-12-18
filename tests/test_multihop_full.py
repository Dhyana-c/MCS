from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bench.multihop_rag.data import MultiHopDoc, MultiHopQuery
from bench.multihop_rag.full_eval import CappedModel, build, evaluate, read, write
from mcs import Graph, RequestBudget
from mcs.core.request_budget import BudgetError
from mcs_agent.llms import OpenAIAgentLLM
from mcs_agent.trace import ChatTrace
from tests.graph_helpers import company


def test_full_budget_reservation(tmp_path, monkeypatch):
    monkeypatch.setenv("MCS_API_KEY", "mock")
    args = SimpleNamespace(model="mock", folder=tmp_path, cap=50000, base_url="http://localhost")
    model = CappedModel(args)
    answer = SimpleNamespace(
        trace=SimpleNamespace(
            token_usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, reasoning_tokens=2)
        )
    )
    fake = Mock(return_value=answer)
    monkeypatch.setattr(OpenAIAgentLLM, "chat", fake)
    model.chat([{"content": "qa"}], [])
    assert model.counts["charged"] == 15
    with pytest.raises(BudgetError):
        CappedModel(args).chat([{"content": "qa"}], [])
    assert fake.call_count == 1


def test_full_build_readback_and_no_repeat(tmp_path, monkeypatch):
    args = SimpleNamespace(folder=tmp_path, chunk=1400, workers=2)
    (tmp_path / "cache").mkdir()
    (tmp_path / "answers").mkdir()
    write(tmp_path / "usage.json", {})
    graph = Graph(tmp_path / "graph.db", budget=RequestBudget(strict=False))
    text, data = company(1)
    graph.writer.ask = Mock(return_value=data)
    monkeypatch.setattr(graph.writer, "resolve", lambda *args: ({}, {}))
    monkeypatch.setattr(
        graph.index,
        "refresh",
        lambda *args: graph.store.db.execute("DELETE FROM vector_jobs") and graph.store.db.commit(),
    )
    docs = [MultiHopDoc(i, text, url=i) for i in "AB"]
    report = {}
    try:
        build(graph, docs, args, report)
        assert report["verified_articles"] == 2
        build(graph, docs, args, report)
        assert graph.writer.ask.call_count == 2
        traces = []

        def respond(q):
            traces.append(ChatTrace(q, "Insufficient information."))
            return "Insufficient information."

        agent = SimpleNamespace(memory=graph, chat=Mock(side_effect=respond))
        q = MultiHopQuery("Unknown?", "Insufficient information.", "null_query")
        for _ in range(2):
            evaluate(agent, traces, [q], tmp_path, report, SimpleNamespace(blocked=False))
        assert agent.chat.call_count == 1 and report["metrics"]["all"]["exact"] == 1
        assert read(tmp_path / "answers" / (q.query_id + ".json"))["cited_recall"] is None
    finally:
        graph.shutdown()


def test_quarantine_preserves_grounded_rows_only():
    from bench.multihop_rag.full_eval import isolate_invalid
    from mcs.core.ingest import validate

    text, data = company(2)
    data["events"][0]["time"] = "Thursday"
    data["entities"][-1]["quote"] = "never in source"
    result = isolate_invalid(text, data)
    validate(text, result)
    assert not result["events"] and result["facts"]
    assert {r["section"] for r in result["rejected"]} == {"entities", "facts", "events"}


def test_transient_windows_reader_lock():
    from bench.multihop_rag.graph_eval import replace_checkpoint

    tmp = Mock()
    tmp.replace.side_effect = [PermissionError(), None]
    replace_checkpoint(tmp, "report.json")
    assert tmp.replace.call_count == 2
