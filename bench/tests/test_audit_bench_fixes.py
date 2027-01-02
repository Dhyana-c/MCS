"""Bench-side regression tests for BEAM termination guards and LoCoMo judge retries."""

from __future__ import annotations

import pytest

from bench.beam.beam_eval import _BAD_TERMINATIONS
from bench.locomo.metrics import _call_judge_llm, _parse_verdict


def test_eval_termination_blacklist_and_locomo_judge_retry():
    assert {"budget", "error", "truncated", "shutting_down"} <= _BAD_TERMINATIONS
    assert _parse_verdict("no json")["parse_error"] is True
    calls = {"n": 0}

    def flaky(_msgs, _tools):
        calls["n"] += 1
        return "oops" if calls["n"] < 2 else '{"correct": true, "reason": "ok"}'

    res = _call_judge_llm("q", "r", 4, "g", None, flaky)
    assert res == {"correct": True, "reason": "ok"}
    assert calls["n"] == 2
    with pytest.raises(RuntimeError, match="3"):
        _call_judge_llm("q", "r", 4, "g", None, lambda _m, _t: "still broken")


def test_rejudge_judge_failure_is_an_abstention_not_a_wrong_vote(tmp_path, monkeypatch):
    import json

    from bench.locomo.scripts import rejudge as module

    calls = {"n": 0}

    def flaky(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("judge down")
        return True

    monkeypatch.setattr(module, "judge_correct", flaky)
    src = tmp_path / "in.jsonl"
    src.write_text(
        json.dumps({"qid": "q1", "category": 4, "question": "q", "reply": "r"}) + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "out.jsonl"
    overall, swings = module.rejudge(src, out, None, n=3, workers=1)
    assert overall == 1.0 and swings == []
    assert json.loads(out.read_text(encoding="utf-8"))["judge_votes"] == [None, True, True]

    # [None, None, True] -> True (1 valid yes beats 0 valid no).
    seq = iter([RuntimeError("d1"), RuntimeError("d2"), True])

    def _one_yes(*_args, **_kwargs):
        val = next(seq)
        if isinstance(val, Exception):
            raise val
        return val

    monkeypatch.setattr(module, "judge_correct", _one_yes)
    out2 = tmp_path / "out2.jsonl"
    overall2, swings2 = module.rejudge(src, out2, None, n=3, workers=1)
    assert overall2 == 1.0 and swings2 == []
    rec2 = json.loads(out2.read_text(encoding="utf-8"))
    assert rec2["judge_correct"] is True and rec2["judge_votes"] == [None, None, True]

    # [None, True, False] -> None (tie among valid votes, excluded from denominator).
    seq_tie = iter([RuntimeError("d1"), True, False])

    def _tie(*_args, **_kwargs):
        val = next(seq_tie)
        if isinstance(val, Exception):
            raise val
        return val

    monkeypatch.setattr(module, "judge_correct", _tie)
    out3 = tmp_path / "out3.jsonl"
    overall3, swings3 = module.rejudge(src, out3, None, n=3, workers=1)
    assert overall3 == 0.0 and len(swings3) == 1
    assert json.loads(out3.read_text(encoding="utf-8"))["judge_correct"] is None

    # [None, None, None] -> None (no valid votes, excluded from denominator).
    def _all_fail(*_args, **_kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr(module, "judge_correct", _all_fail)
    out4 = tmp_path / "out4.jsonl"
    overall4, swings4 = module.rejudge(src, out4, None, n=3, workers=1)
    assert overall4 == 0.0 and len(swings4) == 1
    assert json.loads(out4.read_text(encoding="utf-8"))["judge_correct"] is None


def test_locomo_judge_and_abstention_escape_repair_and_eq_retry():
    from bench.abstention_eval import _decode_json_object
    from bench.locomo.judge_eval import parse_verdict

    v = parse_verdict(
        'Note:\n```json\n{"verdict": "CORRECT", "correct": 1, "reason": "Matches a \\cdot b"}\n```\nDone'
    )
    assert v["verdict"] == "CORRECT" and r"\cdot" in v["reason"]
    with pytest.raises(ValueError):
        parse_verdict('{"verdict": "CORRECT", "correct": 1, "correct": 1, "reason": "dup"}')
    assert _decode_json_object('```json\n{"label": "ABSTAIN", "reason": "x \\left(1)"}\n```')["label"] == "ABSTAIN"
