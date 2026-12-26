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
    args = SimpleNamespace(folder=tmp_path, chunk=1400, workers=2, resolve_workers=2)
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
    from mcs.core.bulk import isolate_invalid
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


def test_retry_selection_ignores_correctness(tmp_path):
    from bench.multihop_rag.full_eval import retry_output

    write(tmp_path / "report.json", dict(status="complete", answered=2))
    (tmp_path / "answers").mkdir()
    write(tmp_path / "answers" / "1.json", dict(termination="budget", exact=True))
    write(tmp_path / "answers" / "2.json", dict(termination="implicit", exact=False))
    out, _, ids = retry_output(
        tmp_path, [SimpleNamespace(query_id=k) for k in ["1", "2"]], 120000
    )
    assert ids == ["1"]
    assert (out / "answers" / "2.json").exists() and not (out / "answers" / "1.json").exists()


def test_recheck_changed_candidates(tmp_path):
    with_graph = Graph(tmp_path / "choices.db")
    try:
        writer = with_graph.writer
        writer.llm = Mock(spec=["chat"])
        from mcs.core.request_budget import RequestBudget

        writer.budget = RequestBudget(strict=False)
        writer.ask = Mock(return_value={"matches": {"a": "k0"}})
        memo = {}
        groups = [{"id": "a", "item": "甲", "candidates": {"E1": ["甲"]}}]
        with writer.reuse_decisions(memo):
            assert writer.choose(groups) == {"a": "E1"}
        with writer.reuse_decisions(memo):
            assert writer.choose(groups) == {"a": "E1"}
            assert writer.ask.call_count == 1
            groups[0]["candidates"]["E2"] = ["甲"]
            writer.choose(groups)
            assert writer.ask.call_count == 2
    finally:
        with_graph.shutdown()


def test_parallel_waves_keep_each_document_order():
    from mcs.core.bulk import batches

    jobs = [(n, d) for d in "abcd" for n in range(4)]
    waves = list(batches(jobs, 3))
    assert all(len(wave) == len({doc for _, doc in wave}) for wave in waves)
    for doc in "abcd":
        assert [n for wave in waves for n, d in wave if d == doc] == list(range(4))


def test_parallel_questions_are_isolated(tmp_path):
    import threading

    barrier = threading.Barrier(2)

    class Agent:
        memory = Mock()

        def chat(self, prompt):
            barrier.wait(timeout=5)
            ans = prompt.splitlines()[0]
            self.on_trace(
                ChatTrace(prompt, ans, termination="budget" if ans == "A" else "implicit")
            )
            return ans

    (tmp_path / "answers").mkdir()
    write(tmp_path / "usage.json", {})
    a = Agent()
    a.memory.search.return_value = ""
    questions = [MultiHopQuery(k, k, "null_query") for k in "AB"]
    report = {"query_workers": 2}
    evaluate(a, [], questions, tmp_path, report, SimpleNamespace(blocked=False))
    assert report["metrics"]["all"]["exact"] == 0.5
    assert report["terminations"] == {"budget": 1, "implicit": 1}
    assert not hasattr(a, "on_trace")


def test_bulk_centers_then_final_views(tmp_path):
    np = pytest.importorskip("numpy")
    encoder = SimpleNamespace(
        dim=2, fingerprint="fixture", encode=lambda texts: np.ones((len(texts), 2), dtype="<f4")
    )
    graph = Graph(tmp_path / "two-step.db", embedding=encoder)
    try:
        text, data = company()
        graph.ingest(text, data=data, defer_neighborhoods=True)
        assert graph.store.rows("SELECT count(*) FROM vectors WHERE hop IS NULL")[0][0] == 18
        assert graph.store.rows("SELECT count(*) FROM vector_jobs")[0][0] == 20
        graph.index.refresh(50, batch_size=256)
        assert graph.store.rows("SELECT count(*) FROM vectors WHERE hop IS NOT NULL")[0][0] == 18
        assert not graph.store.rows("SELECT * FROM vector_jobs")
    finally:
        graph.shutdown()


def test_unparseable_chunk_retains_text_without_claims(tmp_path):
    from mcs.core.bulk import extract

    writer = SimpleNamespace(
        ask=Mock(side_effect=ValueError("invalid")), budget=RequestBudget(strict=False)
    )
    path = tmp_path / "failed.json"
    result = extract(writer, "original", path)
    assert writer.ask.call_count == 4
    assert result["rejected"][0]["section"] == "unparsed_chunk"
    assert not any(result[k] for k in ("events", "facts", "entities"))
    assert read(path) == result


def test_extract_cache_rejects_model_or_prompt_change(tmp_path):
    from mcs.core.bulk import extract
    from mcs.core.ingest import EXTRACT

    path = tmp_path / "chunk.json"
    writer_a = SimpleNamespace(
        llm=SimpleNamespace(model="model-a"),
        budget=RequestBudget(strict=False),
        ask=lambda system, text: {
            "entities": [{"id": "a", "name": "Alice", "quote": "Alice"}],
            "facts": [],
            "events": [],
        },
    )
    assert extract(writer_a, "Alice is here.", path)["entities"][0]["name"] == "Alice"
    assert path.with_suffix(".meta.json").is_file()

    writer_same = SimpleNamespace(
        llm=SimpleNamespace(model="model-a"),
        budget=RequestBudget(strict=False),
        ask=lambda *a: (_ for _ in ()).throw(AssertionError("should reuse cache")),
    )
    assert extract(writer_same, "Alice is here.", path)["entities"][0]["name"] == "Alice"

    writer_b = SimpleNamespace(
        llm=SimpleNamespace(model="model-b"),
        budget=RequestBudget(strict=False),
        ask=lambda *a: (_ for _ in ()).throw(AssertionError("should reject before ask")),
    )
    with pytest.raises(ValueError, match="Extraction cache mismatch"):
        extract(writer_b, "Alice is here.", path)

    meta = path.with_suffix(".meta.json")
    assert EXTRACT
    meta.write_text('{"model":"model-a","prompt_sha":"old"}', encoding="utf-8")
    with pytest.raises(ValueError, match="Extraction cache mismatch"):
        extract(writer_a, "Alice is here.", path)


@pytest.mark.parametrize("grading", [False, True])
def test_repair_does_not_force_grading(tmp_path, monkeypatch, grading):
    import sys

    from bench.multihop_rag import full_eval as runner

    question = MultiHopQuery("question", "answer", "comparison_query")
    monkeypatch.setenv("MCS_API_KEY", "mock")
    monkeypatch.setattr(
        runner, "MultiHopDataLoader", lambda: SimpleNamespace(load=lambda: ([], [question]))
    )
    agent = Mock()
    monkeypatch.setattr(runner, "create_agent", Mock(return_value=agent))
    monkeypatch.setattr(runner, "CappedModel", lambda args: SimpleNamespace(counts={}))
    for name in ("repair", "build", "evaluate", "grade"):
        monkeypatch.setattr(runner, name, Mock())
    baseline = tmp_path / "base"
    folder = tmp_path / "repair"
    opts = ["--model", "mock", "--base-url", "http://localhost", "--count", "1"]
    monkeypatch.setattr(sys, "argv", ["full_eval", str(baseline), *opts])
    runner.main()
    runner.grade.assert_not_called()
    (baseline / "graph.db").touch()
    write(baseline / "report.json", dict(verified_articles=0))
    write(baseline / "usage.json", dict(charged=0))
    monkeypatch.setattr(
        sys,
        "argv",
        ["full_eval", str(folder), *opts, "--repair-from", str(baseline)]
        + (["--grade"] if grading else []),
    )
    runner.main()
    runner.repair.assert_called_once()
    assert runner.grade.call_count == int(grading)
    assert read(folder / "report.json")["answer_grading"] is grading


def test_cached_retrieval_distinguishes_partial_and_complete_hits(tmp_path):
    (tmp_path / "answers").mkdir()
    write(tmp_path / "usage.json", {})
    queries = []
    for i, rank in enumerate([["A", "B"], ["A", "C", "B"], ["A"]]):
        q = MultiHopQuery(str(i), "answer", "comparison_query")
        queries.append(q)
        write(
            tmp_path / "answers" / (q.query_id + ".json"),
            dict(
                type=q.question_type,
                termination="implicit",
                gold=["A", "B"],
                ranked=[],
                ranked_docs=[],
                ranked_used=rank,
                exact=False,
                gold_span_coverage=None,
                chunk_recall_at_5=None,
                seconds=0,
            ),
        )
    report = {}
    evaluate(None, [], queries, tmp_path, report, None)
    summary = report["retrieval_summary"]
    assert summary["hit@2"] == 1
    assert summary["all_hit@2"] == pytest.approx(1 / 3)
    assert summary["all_hit@10"] == pytest.approx(2 / 3)


def test_query_snapshot_pauses_and_resumes_without_rebuilding(tmp_path, monkeypatch):
    import sys

    from bench.multihop_rag import full_eval as runner

    questions = [MultiHopQuery(str(i), "answer", "comparison_query") for i in range(2)]
    monkeypatch.setenv("MCS_API_KEY", "mock")
    monkeypatch.setattr(
        runner, "MultiHopDataLoader", lambda: SimpleNamespace(load=lambda: ([], questions))
    )
    agent = Mock()
    agent.memory.store.rows.return_value = []
    monkeypatch.setattr(runner, "create_agent", Mock(return_value=agent))
    monkeypatch.setattr(runner, "CappedModel", lambda args: SimpleNamespace(counts={}))
    for name in ("repair", "build", "evaluate", "grade"):
        monkeypatch.setattr(runner, name, Mock())
    baseline, output = tmp_path / "baseline", tmp_path / "query"

    def run(path, *opts):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "full_eval",
                str(path),
                "--model",
                "mock",
                "--base-url",
                "http://localhost",
                "--count",
                "2",
                *opts,
            ],
        )
        runner.main()
        return read(path / "report.json")

    run(baseline)
    (baseline / "graph.db").touch()
    write(baseline / "report.json", dict(status="complete", verified_articles=0, graph={}))
    write(baseline / "usage.json", dict(charged=999))
    opts = ["--query-from", str(baseline), "--window", "120000"]
    assert run(output, *opts, "--stop-after", "1")["status"] == "paused"
    assert len(runner.evaluate.call_args.args[2]) == 1
    assert read(output / "usage.json")["charged"] == 0
    write(output / "usage.json", dict(charged=13))
    with pytest.raises(SystemExit):
        run(output, *opts, "--resume", "--window", "50000")
    assert run(output, *opts, "--resume")["status"] == "complete"
    assert read(output / "usage.json")["charged"] == 13
    assert read(baseline / "usage.json")["charged"] == 999
    assert len(runner.evaluate.call_args.args[2]) == 2
    runner.build.assert_called_once()
    runner.repair.assert_not_called()
    runner.grade.assert_not_called()
