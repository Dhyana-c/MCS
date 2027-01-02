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
