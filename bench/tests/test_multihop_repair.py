"""Synthetic contract tests. No fixture decisions are used by the live runner."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

from bench.multihop_rag.data import MultiHopQuery
from bench.multihop_rag.full_eval import read, write
from bench.multihop_rag.repair import JUDGE, grade, repair
from mcs import Graph
from mcs.core.supplement import REPAIR
from tests.graph_helpers import company


def test_repair_is_source_bound_and_resumable(tmp_path):
    graph = Graph(tmp_path / "graph.db")
    try:
        text, data = company(1)
        data["facts"][0]["refs"] = ["D"]
        data["facts"][1]["refs"] = []
        graph.ingest(text, data=data)

        def respond(system, raw):
            assert system == REPAIR
            payload = json.loads(raw)
            keys = {v: k for k, v in payload["entities"].items()}
            return {"links": {"p0": [keys["研发部"], keys["公司甲"]], "p1": []}}

        graph.writer.ask = Mock(side_effect=respond)
        report = {}
        for _ in range(2):
            repair(graph, tmp_path, 2, report, SimpleNamespace(counts={}))
        assert report["pending_before"] == 2
        assert report["pending_after"] == 1
        assert graph.writer.ask.call_count == 1
        assert len(graph.store.rows("SELECT * FROM events")) == 1
        assert not graph.store.rows("PRAGMA foreign_key_check")
    finally:
        graph.shutdown()


def test_repair_rejects_unverifiable_name(tmp_path):
    g = Graph(tmp_path / "graph.db")
    try:
        text, data = company(1)
        data["facts"][0]["refs"] = []
        g.ingest(text, data=data)
        g.writer.ask = Mock(return_value={"links": {"p0": ["e0", "Nonexistent"]}})
        report = {}
        repair(g, tmp_path, 1, report, SimpleNamespace(counts={}))
        assert report["repair"]["invalid_response"] == 1
        assert report["pending_after"] == 1
        assert g.writer.ask.call_count == 3
    finally:
        g.shutdown()


def test_grade_is_separate_and_uses_model(tmp_path):
    graph = Graph(tmp_path / "graph.db")
    try:
        q = MultiHopQuery("question", "yes", "comparison_query")
        (tmp_path / "answers").mkdir()
        write(
            tmp_path / "answers" / f"{q.query_id}.json",
            dict(reply="Yes. Explanation", termination="implicit"),
        )
        graph.writer.ask = Mock(return_value=dict(correct=True, reason="equivalent"))
        report = dict(metrics={"all": {"n": 1}})
        grade(graph, tmp_path, [q], 2, report, SimpleNamespace(counts={}))
        assert graph.writer.ask.call_args.args[0] == JUDGE
        assert report["metrics"]["all"]["judge_accuracy"] == 1
        assert read(tmp_path / "grades" / f"{q.query_id}.json")["correct"] is True
    finally:
        graph.shutdown()
