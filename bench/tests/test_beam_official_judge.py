"""Unit tests for BEAM official atomic Nugget + Kendall Tau-b scorer."""

from __future__ import annotations

import math

import pytest

from bench.beam.official_judge import kendall_tau_b, score_event_ordering, score_nuggets


def test_kendall_tau_b_exact_values():
    assert math.isclose(kendall_tau_b([0, 1, 2, 3], [1, 2, 3, 4]), 1.0)
    assert math.isclose(kendall_tau_b([0, 1, 2, 3], [4, 3, 2, 1]), -1.0)
    assert math.isclose(kendall_tau_b([0, 1, 2], [1, 3, 2]), 1 / 3)
    # All-tied predictions yield 0.0 instead of dividing by zero.
    assert kendall_tau_b([0, 1, 2], [1, 1, 1]) == 0.0


def test_score_nuggets_computes_atomic_mean():
    res = score_nuggets([1, 1, 1, 1, 0], 5)
    assert res["score"] == 0.8
    assert res["hits"] == 4 and res["total"] == 5
    with pytest.raises(ValueError, match="Expected 3 nugget"):
        score_nuggets([1, 0], 3)


def test_score_event_ordering_combines_coverage_and_order():
    # Perfect order, full coverage -> 1.0
    assert score_event_ordering([1, 2, 3], 3)["score"] == 1.0
    # Reversed order, full coverage -> 0.0
    rev = score_event_ordering([3, 2, 1], 3)
    assert rev["score"] == 0.0 and rev["tau_b"] == -1.0 and rev["recall"] == 1.0
    # Two of four matched in correct order -> 0.5 * 1.0 = 0.5
    partial = score_event_ordering([1, None, 2, None], 4)
    assert partial["score"] == 0.5 and partial["recall"] == 0.5 and partial["tau_b"] == 1.0
    # Nothing matched -> 0.0
    assert score_event_ordering([None, None], 2)["score"] == 0.0
    # Single match credits coverage directly.
    one = score_event_ordering([None, 1, None], 3)
    assert one["recall"] == round(1 / 3, 4) and one["score"] == round(1 / 3, 4)


def test_rubric_judge_uses_exact_raw_reply_half_credit_and_resumes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from bench.beam import official_judge as judge
    from mcs.core.checkpoint import write

    template = tmp_path / "prompts.py"
    template.write_text(
        "raise AssertionError()\nunified_llm_judge_base_prompt = '<rubric_item> | <llm_response>'"
    )
    prompt = judge._rubric_prompt(template)
    calls = []

    def chat(messages, tools):
        assert len(messages) == 1 and messages[0]["role"] == "user"
        calls.append(messages[0]["content"])
        return SimpleNamespace(content='{"score":0.5}' if "first" in calls[-1] else '{"score":1}')

    monkeypatch.setattr(
        judge, "_make_model", lambda *a, **kw: SimpleNamespace(chat=chat, counts={})
    )
    q = dict(id="q-00", ability="event_ordering", question="Sequence?", rubric=["first", "second"])
    write(tmp_path / "q-00.json", {"question": "Sequence?", "reply": "Text [R1]"})
    for _ in range(2):
        report = judge.run_rubric_judge(
            dict(conversation_id=0, questions=[q]),
            {"E": tmp_path, "F": tmp_path},
            tmp_path / "judge",
            prompt=prompt,
            model_name="fake",
            base_url="",
            workers=1,
            cap=1000,
        )
        assert report["results"]["E"] == report["results"]["F"]
        assert report["results"]["E"]["llm_judge_score"] == 0.75
    assert calls == ["first | Text [R1]", "second | Text [R1]"]


def test_binary_diagnostic_rejects_half_credit():
    with pytest.raises(ValueError, match="binary"):
        score_nuggets([0.5], 1)


@pytest.fixture
def beam_case(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from bench.beam import official_judge as judge
    from mcs.core.checkpoint import write

    q = dict(id="q-00", ability="recall", question="Which?", rubric=["Correct color"])
    record = dict(id="q-00", ability="recall", question="Which?", reply="Green")
    write(tmp_path / "q-00.json", record)
    model = SimpleNamespace(counts={}, chat=lambda *_: SimpleNamespace(content='{"score":1}'))
    monkeypatch.setattr(judge, "_make_model", lambda *a, **kw: model)
    conv = dict(conversation_id="c", questions=[q])

    def run(diagnostic=False):
        args = (conv, {"arm": tmp_path}, tmp_path / "judge")
        if diagnostic:
            return judge.run_official_judge(*args, workers=1)
        return judge.run_rubric_judge(
            *args,
            prompt="<rubric_item> / <llm_response>",
            model_name="mock",
            base_url="",
            cap=10000,
            workers=1,
        )

    return run, record, model, conv


@pytest.mark.parametrize("field", ["id", "ability", "question", "reply_sha", "duplicate"])
def test_beam_does_not_accept_mismatched_answer_or_duplicate_question(beam_case, tmp_path, field):
    from mcs.core.checkpoint import write

    run, record, _, conv = beam_case
    if field == "duplicate":
        conv["questions"] *= 2
    else:
        record[field] = "wrong"
    write(tmp_path / "q-00.json", record)
    with pytest.raises(ValueError):
        run()


@pytest.mark.parametrize("bad", [2, True, "bad", "1", "1.0"])
def test_beam_rejects_bad_cached_score(beam_case, tmp_path, bad):
    from mcs.core.checkpoint import write

    run, *_ = beam_case
    run()
    path = next((tmp_path / "judge/criteria").glob("*.json"))
    write(path, {"score": bad})
    with pytest.raises(ValueError):
        run()


def test_beam_diagnostic_does_not_publish_without_every_verdict(beam_case, tmp_path):
    run, *_ = beam_case
    with pytest.raises(RuntimeError, match="incomplete"):
        run(diagnostic=True)
    assert not (tmp_path / "judge/report.json").exists()


def test_beam_diagnostic_rejects_missing_question(beam_case, tmp_path):
    from mcs.core.checkpoint import write

    run, *_ = beam_case
    write(tmp_path / "q-00.json", {"reply": "Green"})
    with pytest.raises(ValueError):
        run(diagnostic=True)


@pytest.mark.parametrize("term", ["error", "budget", "truncated", "shutting_down"])
def test_beam_rejects_non_answer_termination(beam_case, tmp_path, term):
    from mcs.core.checkpoint import write

    run, record, _, _ = beam_case
    write(tmp_path / "q-00.json", dict(record, termination=term))
    with pytest.raises(ValueError):
        run()


def test_beam_criterion_retains_original_output(beam_case, tmp_path):
    from mcs.core.checkpoint import read

    run, *_ = beam_case
    run()
    data = read(next((tmp_path / "judge/criteria").glob("*.json")))
    assert data["raw"] == '{"score":1}'


def test_aligned_event_metric_penalizes_extras_and_uses_union():
    from bench.beam.official_judge import _align_events, score_aligned_events

    ref = ["a", "b", "c"]
    assert score_aligned_events(ref, ref)["final_score"] == 1
    assert score_aligned_events(tuple(ref), ref)["final_score"] == 1
    assert score_aligned_events(ref, ref[::-1])["final_score"] == 0
    assert score_aligned_events(ref, [])["final_score"] == 0
    extra = _align_events(ref, "A\nX\nC", lambda ref, line: ref == line.lower())
    assert extra["precision"] == extra["recall"] == extra["f1"] == 2 / 3
    assert extra["final_score"] < extra["f1"]
    assert (
        _align_events(ref, "A\nA\nB", lambda ref, line: ref == line.lower())["precision"] == 2 / 3
    )
