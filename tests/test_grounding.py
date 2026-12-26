"""Source-grounding contract: names, event dates and the single re-extraction retry."""

import json

import pytest

from mcs import Graph, RequestBudget
from mcs.core.ingest import date_grounded, validate, verbatim_in_text
from tests.graph_helpers import counter, provider


def test_verbatim_in_text_ignores_case_and_whitespace_but_not_word_boundaries():
    assert verbatim_in_text("Acme  Corp", "Welcome to ACME corp today")
    assert verbatim_in_text("星海科技", "张三在星海科技工作")
    assert not verbatim_in_text("Art", "Arthur arrived")
    assert verbatim_in_text("Art", "Art arrived")
    assert not verbatim_in_text("  ", "anything")


def test_date_grounded_reads_year_and_numeric_month_day_from_evidence():
    assert date_grounded(None, "whenever")
    assert date_grounded("2024", "last year") is False
    assert date_grounded("2024", "in 2024")
    assert date_grounded("2024-01", "2024年1月")
    assert date_grounded("2024-02", "2024年1月") is False
    assert date_grounded("2024-03-03", "2024-03-03")
    assert date_grounded("2024-03-03", "2024-03") is False
    assert date_grounded("2024-03", "2024-03-03")
    # Either end of a range phrase may support the anchor.
    assert date_grounded("2024-03-05", "2024-03-01 to 2024-03-05")
    assert date_grounded("2024-03-06", "2024-03-01 to 2024-03-05") is False
    assert date_grounded("2024-05-08", "May 8, 2024")


def _data(**entity):
    return {"entities": [dict({"id": "a", "quote": "星海科技"}, **entity)], "facts": [], "events": []}


def test_validate_requires_entity_names_to_come_from_the_source():
    body = "张三在星海科技工作。"
    validate(body, _data(name="星海科技"))
    with pytest.raises(ValueError, match="does not match source"):
        validate(body, _data(name="星海科技有限公司"))
    with pytest.raises(ValueError, match="does not match source"):
        validate("Arthur arrived.", {"entities": [{"id": "a", "name": "Art", "quote": "Arthur"}],
                                     "facts": [], "events": []})


def test_validate_requires_event_dates_to_be_readable_from_their_time_evidence():
    def event(time, date, through=None):
        return {
            "entities": [{"id": "a", "name": "张三", "quote": "张三"}],
            "facts": [],
            "events": [
                {"text": "joined", "refs": ["a"], "quote": f"张三于{time}入职", "time": time,
                 "date": date, "through": through}
            ],
        }

    validate("张三于2024年3月入职", event("2024年3月", "2024-03"))
    validate("张三于2024年3月到2024年5月入职", event("2024年3月到2024年5月", "2024-03", "2024-05"))
    for time, date, through in [
        ("去年", "2024", None),
        ("2024年3月", "2024-04", None),
        ("2024年3月", "2023-03", None),
        ("2024年3月到2024年5月", "2024-03", "2024-06"),
    ]:
        with pytest.raises(ValueError, match="does not match source"):
            validate(f"张三于{time}入职", event(time, date, through))


def test_generated_extraction_retries_once_on_structural_errors(tmp_path):
    calls = []

    def complete(payload):
        calls.append(payload)
        if len(calls) == 1:
            # Valid JSON with a missing section: not a parse error, still unusable.
            return {"content": json.dumps({"entities": []})}
        return {
            "content": json.dumps(
                {
                    "entities": [{"id": "a", "name": "Alice", "quote": "Alice"}],
                    "facts": [],
                    "events": [],
                }
            )
        }

    g = Graph(str(tmp_path / "retry.db"), llm=provider(complete), budget=RequestBudget(counter=counter))
    try:
        result = g.ingest("Alice is here.")
        assert result["entities"] == {"a": result["entities"]["a"]}
        assert len(calls) == 2
        assert calls[1]["messages"][1]["content"].startswith(
            "The previous output failed JSON parsing or evidence validation"
        )
    finally:
        g.shutdown()


def test_generated_extraction_gives_up_after_the_retry(tmp_path):
    calls = []

    def complete(payload):
        calls.append(payload)
        return {"content": json.dumps({"entities": [{"id": "a", "name": "Nobody", "quote": "nobody"}]})}

    g = Graph(str(tmp_path / "retry.db"), llm=provider(complete), budget=RequestBudget(counter=counter))
    try:
        with pytest.raises(ValueError, match="does not match source"):
            g.ingest("Someone is here.")
        assert len(calls) == 2
    finally:
        g.shutdown()
