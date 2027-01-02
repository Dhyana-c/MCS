"""Offline tests for the BEAM benchmark harness."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from bench.beam.beam_eval import (
    _format_reference,
    _select_questions,
    _strip_citations_for_judge,
    _strip_json,
    _usage_tokens,
    format_turn_line,
    load_conversation,
    run_judge,
    run_mcs_qa,
)
from mcs import Graph, RequestBudget
from mcs.core.checkpoint import write
from mcs.core.llms import AgentLLMInterface, AssistantMessage, LLMCallTrace, TokenUsage


def test_format_turn_and_all_ten_references():
    line = format_turn_line({"role": "user", "id": 3, "time_anchor": "May-1-2024", "content": "Hello"})
    assert line == "[Time Anchor: May-1-2024] [Turn 3] User: Hello\n"
    line_no_anchor = format_turn_line({"role": "assistant", "id": 4, "time_anchor": None, "content": "Hi"})
    assert line_no_anchor == "[Turn 4] Assistant: Hi\n"

    assert "no info" in _format_reference("abstention", {"ideal_response": "no info", "why_unanswerable": "missing"})
    ref_cr = _format_reference("contradiction_resolution", {"ideal_answer": "conflict", "topic_questioned": "db"})
    assert "conflict" in ref_cr and "Topic: db" in ref_cr
    ref_sum = _format_reference("summarization", {"ideal_summary": "summary", "key_elements_tested": ["a", "b"]})
    assert "summary" in ref_sum and "a; b" in ref_sum
    assert "syntax" in _format_reference(
        "instruction_following",
        {
            "instruction_being_tested": "use syntax highlighting",
            "expected_compliance": "fenced code",
            "compliance_indicators": ["```python", "```"],
        },
    )
    ref_pf = _format_reference(
        "preference_following",
        {"preference_being_tested": "concise", "non_compliance_signs": ["verbose"]},
    )
    assert "concise" in ref_pf and "verbose" in ref_pf
    assert "chronology" in _format_reference("event_ordering", {"answer": "A then B", "ordering_tested": "chronology"})
    assert "March 29" in _format_reference("information_extraction", {"answer": "March 29", "key_facts_tested": "date"})
    assert "old -> new" in _format_reference("knowledge_update", {"answer": "new", "potential_confusion": "old -> new"})
    assert "step 1" in _format_reference("multi_session_reasoning", {"answer": "yes", "reasoning_steps": ["step 1"]})
    ref_tr = _format_reference("temporal_reasoning", {"answer": "4 weeks", "calculation_required": "double it"})
    assert "4 weeks" in ref_tr and "double it" in ref_tr


def test_strip_json_citations_and_helpers(caplog):
    assert _strip_json('```json\n{"grades": {}}\n```') == {"grades": {}}
    assert _strip_json('Here is the result:\n{"grades": {"A": {"verdict": "PASS"}}}\nDone.') == {
        "grades": {"A": {"verdict": "PASS"}}
    }
    repaired = _strip_json(
        r'{"score": 1.0, "reason": "Matches a \cdot b, \left(x\right), \\cdot, \u00e9, and \uXYZ."}'
    )
    assert repaired["score"] == 1.0
    assert r"a \cdot b" in repaired["reason"]
    assert r"\left(x" in repaired["reason"]
    assert "é" in repaired["reason"]
    assert r"\uXYZ" in repaired["reason"]
    assert "Repaired invalid JSON escape" in caplog.text
    escaped = _strip_json(r'{"score": 0.5, "reason": "already \\cdot escaped"}')
    assert escaped == {"score": 0.5, "reason": r"already \cdot escaped"}
    with pytest.raises(json.JSONDecodeError):
        _strip_json('{"score": 1.0, "reason": "unterminated')
    with pytest.raises(ValueError):
        _strip_json("[1, 2, 3]")
    assert _strip_citations_for_judge("Answer is 42 [R1] [R2].") == "Answer is 42."
    assert _usage_tokens(SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=0)) == 15
    assert _usage_tokens(SimpleNamespace(prompt_tokens=None, completion_tokens=None, total_tokens=9)) == 9
    assert _select_questions({"questions": [{"id": "q-0"}, {"id": "q-1"}]}, 0) == []
    assert len(_select_questions({"questions": [{"id": "q-0"}, {"id": "q-1"}]}, None)) == 2


def test_run_judge_blinding_truncation_and_resume(tmp_path: Path, monkeypatch):
    mcs_dir = tmp_path / "mcs"
    rag_dir = tmp_path / "rag"
    judge_dir = tmp_path / "judge"
    mcs_dir.mkdir()
    rag_dir.mkdir()
    write(mcs_dir / "q-00.json", {"id": "q-00", "reply": "MCS answer [R1] " + ("x" * 24200)})
    write(rag_dir / "q-00.json", {"id": "q-00", "reply": "RAG answer"})

    seen = []

    class FakeJudge:
        def __init__(self):
            self.counts = {"charged": 0, "grade_calls": 0}

        def chat(self, messages, tools):
            payload = json.loads(messages[1]["content"])
            seen.append(payload)
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "grades": {
                            k: {"verdict": "PASS" if "MCS" in v else "PARTIAL", "reason": "ok"}
                            for k, v in payload["candidates"].items()
                        }
                    }
                )
            )

    fake = FakeJudge()
    captured_kwargs = []

    def fake_make_model(*a, **kw):
        captured_kwargs.append(kw)
        return fake

    monkeypatch.setattr("bench.beam.beam_eval._make_model", fake_make_model)
    conv = {
        "conversation_id": "test",
        "questions": [
            {
                "id": "q-00",
                "ability": "information_extraction",
                "question": "Q?",
                "reference": "ref",
                "rubric": ["rub"],
            }
        ],
    }
    args = SimpleNamespace(
        model="fake",
        base_url="http://localhost",
        judge_cap=100000,
        window=50000,
        max_questions=None,
        seed=42,
        qa_workers=1,
        resume=False,
    )
    rep = run_judge(conv, {"mcs": mcs_dir, "rag": rag_dir}, judge_dir, args)
    assert captured_kwargs[0]["temperature"] == 0.0
    assert rep["summary"]["mcs"]["pass_rate"] == 1.0
    assert rep["summary"]["rag"]["rubric_score"] == 0.5
    cands = list(seen[0]["candidates"].values())
    mcs_cand = next(c for c in cands if "MCS" in c)
    assert "[R1]" not in mcs_cand
    assert mcs_cand.endswith("\n[TRUNCATED]")

    # Resume reuses cached q-00.json without calling FakeJudge again.
    args.resume = True
    seen.clear()
    rep2 = run_judge(conv, {"mcs": mcs_dir, "rag": rag_dir}, judge_dir, args)
    assert rep2["summary"]["mcs"]["pass_rate"] == 1.0
    assert seen == []

    # Modifying a candidate answer invalidates the cached Judge verdict.
    write(mcs_dir / "q-00.json", {"id": "q-00", "reply": "Updated answer"})
    rep3 = run_judge(conv, {"mcs": mcs_dir, "rag": rag_dir}, judge_dir, args)
    assert len(seen) == 1
    assert rep3["summary"]["mcs"]["pass_rate"] == 0.0

    # Modifying rubric or reference invalidates the cached Judge verdict even with identical answers.
    seen.clear()
    conv["questions"][0]["rubric"] = ["updated rub"]
    run_judge(conv, {"mcs": mcs_dir, "rag": rag_dir}, judge_dir, args)
    assert len(seen) == 1


def test_run_mcs_qa_wires_answer_thinking_flag(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "g.db"
    g = Graph(db_path, budget=RequestBudget(strict=False))
    g.shutdown()
    created_models = []

    class FakeModel(AgentLLMInterface):
        def __init__(self, kw):
            self.kw = kw
            self.counts = {"charged": 0, "query_calls": 0}
            self.manages_budget = True
            self.calls = 0

        def prepare_payload(self, messages, tools):
            return {"messages": messages, **({"tools": tools} if tools else {})}

        def chat(self, messages, tools):
            self.calls += 1
            return AssistantMessage(
                content="final answer",
                tool_calls=[],
                trace=LLMCallTrace(
                    model="m",
                    latency_ms=1.0,
                    token_usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    timestamp=0.0,
                    request_summary=[],
                    response_summary="final answer",
                    tool_call_names=[],
                ),
            )

    def fake_make_model(*a, **kw):
        m = FakeModel(kw)
        created_models.append(m)
        return m

    monkeypatch.setattr("bench.beam.beam_eval._make_model", fake_make_model)
    monkeypatch.setattr(
        "bench.beam.beam_eval._healthcheck_meter",
        lambda: SimpleNamespace(errors=0, fingerprint="fake:v1:4"),
    )
    conv = {
        "conversation_id": "c1",
        "sessions": [("s1", "hello")],
        "questions": [
            {
                "id": "q-00",
                "ability": "information_extraction",
                "question": "Q?",
                "reference": "r",
                "rubric": ["rub"],
            }
        ],
    }
    args = SimpleNamespace(
        model="flash",
        base_url="http://localhost",
        window=50000,
        max_turns=2,
        qa_cap=100000,
        answer_cap=100000,
        answer_model="flash",
        answer_thinking=True,
        temperature=0.0,
        max_questions=None,
        qa_workers=1,
        resume=False,
    )
    run_mcs_qa(conv, db_path, tmp_path / "mcs_qa", args)
    # Two distinct model instances: searcher (disabled) and answerer (enabled, actually invoked).
    assert len(created_models) == 2
    assert created_models[0].kw.get("thinking", "disabled") == "disabled"
    assert created_models[1].kw["thinking"] == "enabled"
    assert created_models[1].calls == 1


def test_load_beam_parquet_without_external_dataset(tmp_path):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    path = tmp_path / "sample.parquet"
    row = {
        "conversation_id": 42,
        "conversation_seed": {"category": "work", "title": "Meetings"},
        "chat": [[{"role": "user", "id": 1, "content": "Meet Monday.", "time_anchor": None}]],
        "probing_questions": repr({
            "information_extraction": [
                {"question": "When?", "answer": "Monday", "rubric": ["day"]}
            ]
        }),
    }
    pq.write_table(pa.Table.from_pylist([row]), path)
    sample = load_conversation(path, 0)
    assert sample["sessions"] == [("beam_42_batch_1", "[Turn 1] User: Meet Monday.\n")]
    assert sample["questions"][0]["rubric"] == ["day"]
    assert "Monday" in sample["questions"][0]["reference"]
    with pytest.raises(IndexError):
        load_conversation(path, 1)


def test_load_real_beam_100k_sample_if_present():
    parquet = Path("bench/beam/data/100K-00000-of-00001.parquet")
    if not parquet.exists():
        pytest.skip("BEAM 100K dataset not downloaded")
    pytest.importorskip("pyarrow")
    conv = load_conversation(parquet, 0)
    assert conv["conversation_id"] == "1"
    assert len(conv["sessions"]) >= 1
    assert len(conv["questions"]) == 20
    abilities = {q["ability"] for q in conv["questions"]}
    assert len(abilities) == 10
    assert all(q["rubric"] and q["reference"] for q in conv["questions"])
    assert json.dumps(conv["questions"][0], ensure_ascii=False)
