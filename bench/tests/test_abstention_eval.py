"""Offline coverage for answer behavior scoring."""

import json
from types import SimpleNamespace

import pytest

from bench import abstention_eval as audit
from mcs.core.checkpoint import read, write


def test_behavior_metrics_keep_hedges_and_missing_decisions_in_denominator():
    rows = [
        (True, "ABSTAIN"),
        (True, "MIXED"),
        (True, "ANSWER"),
        (True, "OTHER"),
        (False, "ABSTAIN"),
        (False, "ANSWER"),
    ]
    result = audit.summarize(rows)
    assert result["unanswerable"]["abstention_rate"] == 0.25
    assert result["unanswerable"]["counts"]["MIXED"] == 1
    assert result["answerable"]["abstention_rate"] == 0.5


def test_abstention_judge_blind_resume_and_validation(tmp_path):
    data = [("first", "Which?", "Red", True), ("second", "Who?", "Unknown", False)]

    def chat(messages, tools):
        assert json.loads(messages[-1]["content"]) in [
            {"question": "Which?", "answer": "Red"},
            {"question": "Who?", "answer": "Unknown"},
        ]
        if "Red" in messages[-1]["content"]:
            return SimpleNamespace(content='{"label":"ANSWER","reason":"direct"}')
        return SimpleNamespace(content='{"label":"INVALID","reason":"bad"}')

    model = SimpleNamespace(chat=chat, counts={})
    with pytest.raises(RuntimeError, match="incomplete"):
        audit.evaluate(data, tmp_path, model, "test", 1)
    assert not (tmp_path / "report.json").exists()

    def retry(messages, tools):
        assert "Red" not in messages[-1]["content"]
        return SimpleNamespace(content='{"label":"ABSTAIN","reason":"declines"}')

    model.chat = retry
    audit.evaluate(data, tmp_path, model, "test", 1)
    result = read(tmp_path / "report.json")
    assert result["summary"]["answerable"]["abstention_rate"] == 1
    assert result["summary"]["unanswerable"]["abstention_rate"] == 0
    with pytest.raises(ValueError):
        audit.evaluate(data[:-1], tmp_path, model, "test", 1)


def test_multihop_requires_exact_question_and_saved_answer(tmp_path):
    from bench.multihop_rag.data import MultiHopQuery

    q = MultiHopQuery("Which?", "Insufficient information.", "null_query")
    write(
        tmp_path / f"{q.query_id}.json",
        dict(id=q.query_id, query="Wrong", answer="Unknown", question_type=q.question_type),
    )
    with pytest.raises(ValueError):
        list(audit.multihop_rows(tmp_path, [q]))


def test_empty_response_is_not_an_abstention_and_stays_in_denominator(tmp_path):
    audit.evaluate([("q", "Where?", "", True)], tmp_path, SimpleNamespace(counts={}), "test", 1)
    summary = read(tmp_path / "report.json")["summary"]["unanswerable"]
    assert summary["n"] == 1 and summary["counts"]["OTHER"] == 1
    assert summary["abstention_rate"] == 0


def test_locomo_audit_uses_original_ids_and_raw_answers(tmp_path):
    folder = tmp_path / "conv-1"
    folder.mkdir()
    data = [
        {
            "sample_id": "conv-1",
            "qa": [dict(category=5, question="Was this Alice?"), dict(category=1, question="Who?")],
        }
    ]
    write(folder / "config.json", dict(sample="conv-1", ids=[1], data_sha="test"))
    write(folder / "q-1.json", dict(id=1, question="Who?", category=1, raw_reply="Bob", reply="X"))
    assert list(audit.locomo_rows(tmp_path, data, "test", False)) == [
        ("conv-1/1", "Who?", "Bob", False)
    ]
    with pytest.raises(ValueError):
        list(audit.locomo_rows(tmp_path, data, "test", True))
