"""Tests for structured multi-axis context frames and Attention stack."""

from __future__ import annotations

import json

from mcs import Graph, RequestBudget
from mcs.core.adapters import GenericTextAdapter, SourceUnit
from mcs.core.frames import FrameStack, format_frame_tag
from mcs.core.provenance import capture
from mcs_agent.attention import Attention


class _StructuredStubAdapter:
    """Test adapter emitting explicit structured metadata without core NL regexes."""

    def __init__(self, map_fn):
        self._map_fn = map_fn

    def segment(self, text: str) -> list[SourceUnit]:
        return self._map_fn(text)


def test_frame_stack_time_monotonic_and_nested_push_pop():
    stack = FrameStack(place_ttl=2)
    f0 = stack.advance_chunk("S0", "d1", 0, anchor_time="2024-03-03", place="Seattle")
    assert (f0.time_mode, f0.time_value) == ("exact", "2024-03-03")
    assert (f0.place_mode, f0.place_value, f0.depth) == ("exact", "Seattle", 0)

    # No new structured anchor: time becomes after(2024-03-03); place TTL decrements.
    f1 = stack.advance_chunk("S1", "d1", 1)
    assert (f1.time_mode, f1.time_value) == ("after", "2024-03-03")
    assert (f1.place_mode, f1.place_value, f1.place_ttl) == ("exact", "Seattle", 1)

    # Backward explicit anchor pushes a nested frame without rewinding mainline clock.
    f2 = stack.advance_chunk("S2", "d1", 2, anchor_time="2023-06-15", place="Tokyo", depth=1)
    assert f2.depth == 1
    assert (f2.time_mode, f2.time_value) == ("exact", "2023-06-15")
    assert f2.parent_source == "S1"
    assert (stack.stack[0].time_mode, stack.stack[0].time_value) == ("after", "2024-03-03")

    # Next mainline chunk pops the nested aside; place TTL expires to unknown.
    f3 = stack.advance_chunk("S3", "d1", 3)
    assert f3.depth == 0
    assert (f3.time_mode, f3.time_value) == ("after", "2024-03-03")
    assert (f3.place_mode, f3.place_value) == ("unknown", None)


def test_place_expires_on_date_jump_departure_ttl_and_doc_boundary():
    stack = FrameStack(place_ttl=1)
    f0 = stack.advance_chunk("S0", "d1", 0, anchor_time="2024-01-10", place="Austin")
    assert (f0.place_mode, f0.place_value, f0.place_ttl) == ("exact", "Austin", 1)

    # Date jump expires place immediately to unknown.
    f1 = stack.advance_chunk("S1", "d1", 1, anchor_time="2024-01-12")
    assert (f1.time_mode, f1.time_value) == ("exact", "2024-01-12")
    assert (f1.place_mode, f1.place_value) == ("unknown", None)

    # Explicit departure clears place immediately.
    f2 = stack.advance_chunk("S2", "d1", 2, place="Chicago")
    assert (f2.place_mode, f2.place_value) == ("exact", "Chicago")
    f3 = stack.advance_chunk("S3", "d1", 3, departed=True)
    assert (f3.place_mode, f3.place_value) == ("unknown", None)

    # Doc boundary resets both axes to unknown.
    f4 = stack.advance_chunk("S4", "d1", 4, place="Boston")
    assert f4.place_value == "Boston"
    f5 = stack.advance_chunk("S5", "d2", 0)
    assert (f5.time_mode, f5.place_mode) == ("unknown", "unknown")


def test_default_generic_adapter_does_not_guess_dates_or_places_from_prose():
    adapter = GenericTextAdapter()
    text = (
        "# Budget Goal\n"
        "Set the target amount to $5,000 and the end date to December 31, 2026.\n\n"
        "Remember back in 2023-06-15 when I was in Tokyo for Flask and Asana work during the summer summit."
    )
    units = adapter.segment(text)
    assert len(units) == 2
    assert all(u.anchor_time is None and u.place is None and u.role is None for u in units)
    assert units[0].label == "Budget Goal"


def test_graph_build_frames_with_adapter_and_readonly_legacy(tmp_path):
    db_path = tmp_path / "frames.db"
    g = Graph(db_path, budget=RequestBudget(strict=False))
    try:
        empty = {"entities": [], "facts": [], "events": []}
        s0 = g.ingest(
            "Planning session start.",
            doc="session_1",
            chunk="0",
            data=empty,
        )["source"]
        s1 = g.ingest(
            "Continuing the discussion without restating metadata.",
            doc="session_1",
            chunk="1",
            data=empty,
        )["source"]
        s2 = g.ingest(
            "We wrapped up notes and left.",
            doc="session_1",
            chunk="2",
            data=empty,
        )["source"]

        # Default GenericTextAdapter leaves prose frames cleanly unknown.
        g.build_frames()
        assert g.frame_for(s0) is None

        # Explicit SourceAdapter populates time/place/departure cleanly.
        def _segment(text: str) -> list[SourceUnit]:
            p0 = text.index("Planning session")
            p1 = text.index("Continuing")
            p2 = text.index("We wrapped")
            return [
                SourceUnit(p0, p1, anchor_time="2024-04-10", place="Denver"),
                SourceUnit(p1, p2),
                SourceUnit(p2, len(text), departed=True),
            ]

        stats = g.build_frames(adapter=_StructuredStubAdapter(_segment))
        assert stats["session_1"] == 3

        f0 = g.frame_for(s0)
        f1 = g.frame_for(s1)
        f2 = g.frame_for(s2)
        assert f0["time_mode"] == "exact" and f0["time_value"] == "2024-04-10"
        assert f0["place_mode"] == "exact" and f0["place_value"] == "Denver"
        assert f1["time_mode"] == "after" and f1["time_value"] == "2024-04-10"
        assert f2["place_mode"] == "unknown" and f2["place_value"] is None
        assert "time=exact(2024-04-10)" in format_frame_tag(f0)

        with capture() as obs:
            raw = g.read_source(s1)
        assert "[frame: time=after(2024-04-10) place=exact(Denver)]" in raw
        assert obs.spans and obs.spans[0]["source"] == s1

        recalled = g.recall(limit=5)
        assert "[frame: time=after(2024-04-10)" in recalled

        searched = g.search("discussion", mode="keyword", kind="chunk")
        assert "[frame: time=after(2024-04-10)" in searched
    finally:
        g.shutdown()

    ro = Graph(db_path, readonly=True, budget=RequestBudget(strict=False))
    try:
        assert ro.frame_for(s0)["time_value"] == "2024-04-10"
        assert ro.frames_for([s0, s2])[s2]["place_mode"] == "unknown"
    finally:
        ro.shutdown()

    rw = Graph(db_path, budget=RequestBudget(strict=False))
    try:
        with rw.store.write() as db:
            db.execute("DROP TABLE chunk_frames")
    finally:
        rw.shutdown()

    legacy = Graph(db_path, readonly=True, budget=RequestBudget(strict=False))
    try:
        assert legacy.frame_for(s0) is None
        assert "Continuing the discussion" in legacy.read_source(s1)
    finally:
        legacy.shutdown()


def test_attention_frame_stack_switches_with_focus_and_pops():
    att = Attention(question="compare January and April")
    jan = {
        "source": "S1",
        "doc": "batch_1",
        "seq": 0,
        "time_value": "2024-01-01",
        "time_mode": "exact",
        "place_value": "Seattle",
        "place_mode": "exact",
        "depth": 0,
    }
    aside = {
        "source": "S2",
        "doc": "batch_1",
        "seq": 1,
        "time_value": "2023-05-01",
        "time_mode": "exact",
        "place_value": None,
        "place_mode": "unknown",
        "depth": 1,
    }
    apr = {
        "source": "S3",
        "doc": "batch_2",
        "seq": 0,
        "time_value": "2024-04-01",
        "time_mode": "exact",
        "place_value": None,
        "place_mode": "unknown",
        "depth": 0,
    }

    att.apply_frame("jan_topic", "R1", jan)
    att.apply_frame("jan_topic", "R2", aside)
    summary = att.frame_summary()
    assert summary["depth"] == 2
    assert "d=1 batch_1#1 time=exact(2023-05-01) place=unknown" in summary["active"]
    assert "batch_1#0 time=exact(2024-01-01) place=exact(Seattle)" in summary["stack"][0]

    att.switch_focus("apr_topic", "jan_topic")
    assert att.frame_summary() is None
    att.apply_frame("apr_topic", "R3", apr)
    assert "time=exact(2024-04-01)" in att.frame_summary()["active"]

    att.switch_focus("jan_topic", "apr_topic")
    assert att.frame_summary()["depth"] == 2
    popped = att.pop_frame("jan_topic")
    assert popped["source"] == "S2"
    assert att.frame_summary()["depth"] == 1
    assert "Seattle" in att.frame_summary()["active"]

    att.apply_frame("jan_topic", "R4", aside)
    assert att.frame_summary()["depth"] == 2
    att.apply_frame("jan_topic", "R5", apr)
    assert json.dumps(att.frame_summary(), ensure_ascii=False)
    assert "batch_2#0 time=exact(2024-04-01)" in att.frame_summary()["active"]
    assert len(att.frame_summary()["stack"]) == 1
    assert "2024-01-01" in att.frame_summary()["stack"][0]
