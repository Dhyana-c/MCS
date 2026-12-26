"""Tests for multi-axis context frames (time + expirable place) and Attention stack."""

from __future__ import annotations

import json

from mcs import Graph, RequestBudget
from mcs.core.frames import FrameStack, format_frame_tag
from mcs.core.provenance import capture
from mcs_agent.attention import Attention


def test_frame_stack_time_monotonic_and_flashback_push_pop():
    stack = FrameStack(place_ttl=2)
    f0 = stack.advance_chunk(
        "S0",
        "d1",
        0,
        "[Time Anchor: March-03-2024] [Location: Seattle] Starting the sprint planning.",
    )
    assert (f0.time_mode, f0.time_value) == ("exact", "2024-03-03")
    assert (f0.place_mode, f0.place_value, f0.depth) == ("exact", "Seattle", 0)

    # No new date: time becomes after(2024-03-03); deadline does not overwrite cursor.
    f1 = stack.advance_chunk(
        "S1",
        "d1",
        1,
        "We have a deadline on 2024-05-01 and reviewed tasks from 2020-01-01.",
    )
    assert (f1.time_mode, f1.time_value) == ("after", "2024-03-03")
    assert (f1.place_mode, f1.place_value, f1.place_ttl) == ("exact", "Seattle", 1)

    # Flashback cue with an earlier date pushes a nested frame (depth=1).
    f2 = stack.advance_chunk(
        "S2",
        "d1",
        2,
        "Remember back in 2023-06-15 when I was in Tokyo for the launch?",
    )
    assert f2.depth == 1
    assert (f2.time_mode, f2.time_value) == ("exact", "2023-06-15")
    # Enclosing mainline chunk before S2 is S1 (never self-referential S2).
    assert f2.parent_source == "S1"
    # Mainline clock was not rewound.
    assert (stack.stack[0].time_mode, stack.stack[0].time_value) == ("after", "2024-03-03")

    # Next normal chunk pops the nested aside; place TTL expires to unknown.
    f3 = stack.advance_chunk("S3", "d1", 3, "Back to our checklist today.")
    assert f3.depth == 0
    assert (f3.time_mode, f3.time_value) == ("after", "2024-03-03")
    assert (f3.place_mode, f3.place_value) == ("unknown", None)


def test_place_expires_on_date_jump_departure_ttl_and_doc_boundary():
    stack = FrameStack(place_ttl=1)
    f0 = stack.advance_chunk("S0", "d1", 0, "[Date: 2024-01-10] [Place: Austin] Kickoff.")
    assert (f0.place_mode, f0.place_value, f0.place_ttl) == ("exact", "Austin", 1)

    # Date jump expires place immediately to unknown.
    f1 = stack.advance_chunk("S1", "d1", 1, "On 2024-01-12 we reviewed the budget.")
    assert (f1.time_mode, f1.time_value) == ("exact", "2024-01-12")
    assert (f1.place_mode, f1.place_value) == ("unknown", None)

    # Re-establish place then expire via departure cue.
    f2 = stack.advance_chunk("S2", "d1", 2, "I'm currently in Chicago for a workshop.")
    assert (f2.place_mode, f2.place_value) == ("exact", "Chicago")
    f3 = stack.advance_chunk("S3", "d1", 3, "I left the city and we're back online now.")
    assert (f3.place_mode, f3.place_value) == ("unknown", None)

    # Re-establish place then expire on doc boundary.
    f4 = stack.advance_chunk("S4", "d1", 4, "[Location: Boston] Site visit.")
    assert f4.place_value == "Boston"
    f5 = stack.advance_chunk("S5", "d2", 0, "Unrelated follow-up note.")
    assert (f5.time_mode, f5.place_mode) == ("unknown", "unknown")


def test_goal_end_date_and_invalid_calendar_dates_do_not_corrupt_clock():
    stack = FrameStack()
    f0 = stack.advance_chunk("S0", "d1", 0, "[Time Anchor: March-01-2024] Budget kickoff.")
    assert (f0.time_mode, f0.time_value) == ("exact", "2024-03-01")
    f1 = stack.advance_chunk(
        "S1",
        "d1",
        1,
        "Set the target amount to $5,000 and the end date to December 31, 2026.",
    )
    assert (f1.time_mode, f1.time_value) == ("after", "2024-03-01")
    f2 = stack.advance_chunk("S2", "d1", 2, "Today is 2024-02-31 and check 2024-04-31.")
    assert (f2.time_mode, f2.time_value) == ("after", "2024-03-01")


def test_graph_build_frames_read_source_and_readonly_legacy(tmp_path):
    db_path = tmp_path / "frames.db"
    g = Graph(db_path, budget=RequestBudget(strict=False))
    try:
        empty = {"entities": [], "facts": [], "events": []}
        s0 = g.ingest(
            "[Time Anchor: April-10-2024] [Location: Denver] Planning session.",
            doc="session_1",
            chunk="0",
            data=empty,
        )["source"]
        s1 = g.ingest(
            "Continuing the discussion without restating the date.",
            doc="session_1",
            chunk="1",
            data=empty,
        )["source"]
        s2 = g.ingest(
            "We wrapped up notes and returned home.",
            doc="session_1",
            chunk="2",
            data=empty,
        )["source"]
        stats = g.build_frames()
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

    # Legacy DB without chunk_frames still opens and reads cleanly.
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

    # Switching focus isolates coordinate stacks.
    att.switch_focus("apr_topic", "jan_topic")
    assert att.frame_summary() is None
    att.apply_frame("apr_topic", "R3", apr)
    assert "time=exact(2024-04-01)" in att.frame_summary()["active"]

    # Switching back restores the exact previous stack.
    att.switch_focus("jan_topic", "apr_topic")
    assert att.frame_summary()["depth"] == 2
    popped = att.pop_frame("jan_topic")
    assert popped["source"] == "S2"
    assert att.frame_summary()["depth"] == 1
    assert "Seattle" in att.frame_summary()["active"]

    # Returning to mainline frame in same focus pops nested aside automatically.
    att.apply_frame("jan_topic", "R4", aside)
    assert att.frame_summary()["depth"] == 2
    att.apply_frame("jan_topic", "R5", apr)
    assert json.dumps(att.frame_summary(), ensure_ascii=False)
    assert "batch_2#0 time=exact(2024-04-01)" in att.frame_summary()["active"]
    assert len(att.frame_summary()["stack"]) == 1
    assert "2024-01-01" in att.frame_summary()["stack"][0]
