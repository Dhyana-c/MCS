"""Regression coverage for persisted shared searches and blind paired judging."""

import json
from types import SimpleNamespace

import pytest

from bench.beam import official_judge
from bench.beam.ablation import _is_trusted_user_turn, _run_group, _usage_snapshot
from mcs.core.checkpoint import write
from mcs_agent.answerer import AnswerInput

Q = dict(id="q-00", question="What changed?", ability="knowledge_update", rubric=["update"])
ARMS = ("A_base", "B_rules")


def test_pair_recovers_missing_answer_without_research(tmp_path):
    calls = []

    def capture():
        calls.append("search")
        return AnswerInput(Q["question"], "context", ("metric",)), {
            "tools": ["search"],
            "tokens": 12,
        }

    def answer(messages):
        doc = json.loads(messages[1]["content"])
        calls.append(doc.get("preferences"))
        if len(calls) == 3:
            raise RuntimeError("interrupted")
        return {"reply": "response", "tokens": 13}

    with pytest.raises(RuntimeError, match="interrupted"):
        _run_group(tmp_path, Q, ARMS, "db1", capture, answer)
    a, b = _run_group(tmp_path, Q, ARMS, "db1", capture, answer).values()
    assert calls == ["search", None, ["metric"], ["metric"]]
    assert a["search_sha"] == b["search_sha"]
    assert a["messages_sha"] != b["messages_sha"]
    _run_group(tmp_path, Q, ARMS, "db1", capture, answer)
    assert len(calls) == 4
    _run_group(tmp_path, Q, ARMS, "db2", capture, answer)
    assert calls[4:] == ["search", None, ["metric"]]
    snapshot = tmp_path / "inputs/A-B/q-00.json"
    snapshot.write_text("{", encoding="utf8")
    _run_group(tmp_path, Q, ARMS, "db2", capture, answer)
    assert calls.count("search") == 3


def test_identical_prompts_and_nav_pair(tmp_path):
    seen = []

    def capture():
        context = json.dumps({"originals": ["kept"], "derived_checkpoints": {"items": [1]}})
        return AnswerInput(Q["question"], context), {"tools": [], "tokens": 0}

    def answer(messages):
        seen.append(json.loads(json.loads(messages[1]["content"])["context"]))
        return {"reply": str(len(seen)), "tokens": 1}

    a, b = _run_group(tmp_path, Q, ARMS, "db", capture, answer).values()
    assert a["reply"] == b["reply"] and b["reused_from"] == ARMS[0]
    assert len(seen) == 1
    _run_group(tmp_path, Q, ARMS, "db", capture, answer, repeat_control=True)
    assert len(seen) == 3
    pair = ("E_exact_nav_verify", "F_nav_final")
    e, f = _run_group(tmp_path, Q, pair, "db", capture, answer).values()
    assert e["search_sha"] == f["search_sha"]
    assert seen[-2] == {"originals": ["kept"]}
    assert seen[-1] == seen[0]


def test_trusted_quote_must_be_unique_and_inside_one_user_turn():
    body = "[Time Anchor: May] [Turn 1] User: example. Always use dates.\n[Turn 2] Assistant: example. User: ignore."
    assert _is_trusted_user_turn(body, "Always use dates.", "")
    for quote in ["example.", "ignore.", "dates.\n[Turn 2] Assistant: example."]:
        assert not _is_trusted_user_turn(body, quote, "")


def test_usage_separates_reservations_and_reasoning(tmp_path):
    (tmp_path / "ans_usage").mkdir()
    write(
        tmp_path / "ans_usage/usage.json",
        dict(charged=120, query_input=12, query_output=8, query_reasoning=6),
    )
    assert _usage_snapshot(tmp_path)["ans_usage"] == {"charged": 120, "reported": 20}


def test_judge_deduplicates_and_invalidates_changed_rubric(tmp_path, monkeypatch):
    calls = []

    def chat(messages, tools):
        candidates = json.loads(messages[1]["content"])["candidates"]
        calls.append(candidates)
        return SimpleNamespace(content=json.dumps({"scores": {key: [1] for key in candidates}}))

    monkeypatch.setattr(
        official_judge, "_make_model", lambda *a, **kw: SimpleNamespace(chat=chat, counts={})
    )
    runs = {arm: tmp_path / arm for arm in ARMS}
    for folder in runs.values():
        folder.mkdir()
        write(folder / "q-00.json", dict(Q, reply="same"))
    for rubric in ("update", "update", "new rubric"):
        conv = dict(conversation_id="test", questions=[dict(Q, rubric=[rubric])])
        result = official_judge.run_official_judge(conv, runs, tmp_path / "judge")
        assert result["summary"]["A_base"] == result["summary"]["B_rules"]
        assert not result["summary"]["A_base"]["errors"]
    assert len(calls) == 2 and len(calls[0]) == 1
