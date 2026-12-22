"""Offline seam tests for the official native LoCoMo runner."""

from types import SimpleNamespace

import pytest

from bench.locomo.native_eval import (
    official_score,
    ranges_for_turns,
    read_turn_ids,
    select_questions,
    sessions,
)
from mcs.core.graph import Graph


def test_official_source_coordinates_and_question_selection():
    raw = {
        "sample_id": "test",
        "conversation": {
            "session_1_date_time": "1:00 pm on 2 May, 2023",
            "session_1": [
                {"speaker": "Alice", "text": "I enjoy cycling.", "dia_id": "D1:1"},
                {
                    "speaker": "Bob",
                    "text": "I enjoy cycling.",
                    "dia_id": "D1:2",
                    "blip_caption": "a bicycle",
                },
            ],
        },
        "qa": [{"question": str(i), "category": 1 + i % 5} for i in range(20)],
    }
    docs = list(sessions(raw))
    assert "Bob: I enjoy cycling. [shared image: a bicycle]" in docs[0][1]
    turn_ranges = ranges_for_turns(docs)
    assert len(turn_ranges["session_1"]) == 2
    selected = select_questions(raw, 10, 42)
    assert selected == select_questions(raw, 10, 42)
    assert {q["category"] for _, q in selected} == set(range(1, 6))

    g = Graph(":memory:")
    try:
        name, text, _ = docs[0]
        # Preserve a source without making semantic claims.
        g.ingest_document(text, name) if g.writer.llm else None
        from mcs.core import provenance

        original, doc = provenance.manifest(g.store, text, name, "__reality__", None, [text])
        r = g.ingest(
            text, doc=doc, data={"entities": [], "facts": [], "events": []}, location=(original, 0)
        )
        with provenance.capture() as obs:
            g.read_source(r["source"], scope="document")
        trace = SimpleNamespace(observations={"R1": {"tool": "read_source", "spans": obs.spans}})
        assert read_turn_ids(g, trace, turn_ranges) == (["D1:1", "D1:2"], ["D1:1", "D1:2"])
    finally:
        g.shutdown()


def test_official_score_rules():
    pytest.importorskip("nltk")
    assert official_score("The dogs", {"category": 4, "answer": "dog"}) == 1
    assert official_score("Bob, Alice", {"category": 1, "answer": "Alice, Bob"}) == 1
    assert official_score("cycling", {"category": 3, "answer": "cycling; swimming"}) == 1
    assert official_score("It was not mentioned.", {"category": 5}) == 1
    assert official_score("I cannot tell.", {"category": 5}) == 0
