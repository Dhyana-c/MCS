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

    # Next mainline chunk pops the nested aside; the aside spent no mainline place TTL.
    f3 = stack.advance_chunk("S3", "d1", 3)
    assert f3.depth == 0
    assert (f3.time_mode, f3.time_value) == ("after", "2024-03-03")
    assert (f3.place_mode, f3.place_value, f3.place_ttl) == ("exact", "Seattle", 0)
    f4 = stack.advance_chunk("S4", "d1", 4)
    assert (f4.place_mode, f4.place_value) == ("unknown", None)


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


def test_precision_change_is_not_a_rewind():
    stack = FrameStack()
    stack.advance_chunk("S0", "d1", 0, anchor_time="2024-03-03", place="Kyiv")
    # A coarser restatement of the current point keeps the sharper bound and place.
    f1 = stack.advance_chunk("S1", "d1", 1, anchor_time="2024-03")
    assert (f1.depth, f1.time_mode, f1.time_value) == (0, "exact", "2024-03-03")
    assert (f1.place_mode, f1.place_value) == ("exact", "Kyiv")
    # A finer restatement sharpens the point without inventing an aside.
    f2 = stack.advance_chunk("S2", "d1", 2, anchor_time="2024-03-03")
    assert (f2.depth, f2.time_value) == (0, "2024-03-03")
    other = FrameStack()
    other.advance_chunk("S0", "d1", 0, anchor_time="2024-03")
    f3 = other.advance_chunk("S1", "d1", 1, anchor_time="2024-03-03")
    assert (f3.depth, f3.time_mode, f3.time_value) == (0, "exact", "2024-03-03")


def test_adapter_depth_is_preserved_and_same_level_aside_resumes():
    stack = FrameStack()
    outer = stack.advance_chunk("S0", "d1", 0, anchor_time="2024-03-01", depth=1, unit=0)
    inner = stack.advance_chunk("S1", "d1", 1, anchor_time="2024-03-05", depth=2, unit=1)
    assert (outer.depth, inner.depth, inner.parent_source) == (1, 2, "S0")
    assert stack.inside_unit(1) and not stack.inside_unit(0)
    carried = stack.carry("S2", "d1", 2)
    assert (carried.depth, carried.time_value, carried.source) == (2, "2024-03-05", "S2")
    sibling = stack.advance_chunk("S3", "d1", 3, anchor_time="2024-03-09", depth=1, unit=2)
    assert (sibling.depth, [f.depth for f in stack.stack]) == (1, [0, 1])
    assert (sibling.time_value, sibling.parent_source) == ("2024-03-09", outer.parent_source)
    mainline = stack.advance_chunk("S4", "d1", 4)
    assert mainline.depth == 0 and len(stack.stack) == 1


def test_returning_from_a_deeper_aside_resumes_its_parent_without_spending_mainline_ttl():
    stack = FrameStack(place_ttl=2)
    stack.advance_chunk("S0", "d1", 0, anchor_time="2024-03-01", place="Seattle")
    first = stack.advance_chunk("S1", "d1", 1, anchor_time="2023-06-01", depth=1, unit=0)
    deeper = stack.advance_chunk("S2", "d1", 2, anchor_time="2022-01-01", depth=2, unit=1)
    assert (first.depth, first.parent_source) == (1, "S0")
    assert (deeper.depth, deeper.parent_source) == (2, "S1")

    back = stack.advance_chunk("S3", "d1", 3, depth=1, unit=2)
    assert (back.depth, back.source) == (1, "S3")
    assert (back.time_mode, back.time_value) == ("after", "2023-06-01")
    assert back.parent_source == "S0"
    assert stack.inside_unit(2) and not stack.inside_unit(1)
    assert (stack.stack[0].source, stack.stack[0].place_ttl) == ("S0", 2)

    mainline = stack.advance_chunk("S4", "d1", 4)
    assert (mainline.depth, mainline.place_value, mainline.place_ttl) == (0, "Seattle", 1)


def _frames_graph():
    return Graph(":memory:", budget=RequestBudget(strict=False))


def _ingest_parts(g, parts, doc="d"):
    empty = {"entities": [], "facts": [], "events": []}
    return [
        g.ingest(part, doc=doc, chunk=str(i), data=empty)["source"] for i, part in enumerate(parts)
    ]


def _by_markers(markers, **signals):
    """Adapter units split at ``markers`` in order; ``signals`` maps a marker to unit fields."""

    def _segment(text: str) -> list[SourceUnit]:
        starts = [text.index(m) for m in markers] + [len(text)]
        return [
            SourceUnit(starts[i], starts[i + 1], **signals.get(m, {})) for i, m in enumerate(markers)
        ]

    return _StructuredStubAdapter(_segment)


def test_nested_unit_spanning_chunks_keeps_its_time_and_place():
    g = _frames_graph()
    try:
        ids = _ingest_parts(g, ["MAIN-A|", "ASIDE-1|", "ASIDE-2|", "MAIN-B"])
        g.build_frames(
            adapter=_by_markers(
                ("MAIN-A", "ASIDE-1", "MAIN-B"),
                **{
                    "MAIN-A": dict(anchor_time="2024-05-01", place="Lima"),
                    "ASIDE-1": dict(anchor_time="2024-03-01", place="Oslo", depth=1),
                    "MAIN-B": dict(anchor_time="2024-05-03"),
                },
            )
        )
        f0, f1, f2, f3 = (g.frame_for(s) for s in ids)
        assert (f0["depth"], f0["time_value"], f0["place_value"]) == (0, "2024-05-01", "Lima")
        # Every chunk of the nested unit carries that unit's own time and place.
        for frame in (f1, f2):
            assert (frame["depth"], frame["time_value"], frame["place_value"]) == (
                1,
                "2024-03-01",
                "Oslo",
            )
            assert frame["parent_source"] == ids[0]
        assert (f3["depth"], f3["time_mode"], f3["time_value"]) == (0, "exact", "2024-05-03")
    finally:
        g.shutdown()


def test_chunk_with_several_units_takes_its_last_unit():
    g = _frames_graph()
    try:
        ids = _ingest_parts(g, ["ASIDE|MAIN-A|MAIN-B|", "TAIL"])
        g.build_frames(
            adapter=_by_markers(
                ("ASIDE", "MAIN-A", "MAIN-B", "TAIL"),
                **{
                    "ASIDE": dict(anchor_time="2024-03-01", depth=1),
                    "MAIN-A": dict(anchor_time="2024-05-01"),
                    "MAIN-B": dict(anchor_time="2024-05-02"),
                },
            )
        )
        # The aside closes inside the first chunk, which ends on the mainline.
        f0 = g.frame_for(ids[0])
        assert (f0["depth"], f0["time_value"]) == (0, "2024-05-02")
        assert (g.frame_for(ids[1])["time_mode"], g.frame_for(ids[1])["time_value"]) == (
            "after",
            "2024-05-02",
        )

        ids = _ingest_parts(g, ["MAIN-A|ASIDE|", "TAIL"], doc="d2")
        g.build_frames(
            docs=["d2"],
            adapter=_by_markers(
                ("MAIN-A", "ASIDE", "TAIL"),
                **{
                    "MAIN-A": dict(anchor_time="2024-05-01"),
                    "ASIDE": dict(anchor_time="2024-03-01", depth=1),
                },
            ),
        )
        # The chunk ends inside the aside; the mainline clock kept its own anchor.
        f0 = g.frame_for(ids[0])
        assert (f0["depth"], f0["time_value"]) == (1, "2024-03-01")
        tail = g.frame_for(ids[1])
        assert (tail["depth"], tail["time_mode"], tail["time_value"]) == (0, "after", "2024-05-01")
    finally:
        g.shutdown()


def test_empty_frames_are_not_stored_and_rebuild_clears_stale_rows():
    g = _frames_graph()
    try:
        (sid,) = _ingest_parts(g, ["Dated opening line."])
        assert g.build_frames()["d"] == 1
        assert g.store.rows("SELECT COUNT(*) FROM chunk_frames")[0][0] == 0
        g.build_frames(adapter=_by_markers(("Dated",), **{"Dated": dict(anchor_time="2024-05-01")}))
        assert g.frame_for(sid)["time_value"] == "2024-05-01"
        g.build_frames()
        assert g.frame_for(sid) is None
        assert g.store.rows("SELECT COUNT(*) FROM chunk_frames")[0][0] == 0
    finally:
        g.shutdown()


def test_build_frames_only_touches_the_requested_universe():
    g = _frames_graph()
    try:
        _ingest_parts(g, ["Dated opening line."])
        g.ingest(
            "Dated opening line.",
            doc="d",
            chunk="0",
            universe="work",
            data={"entities": [], "facts": [], "events": []},
        )
        adapter = _by_markers(("Dated",), **{"Dated": dict(anchor_time="2024-05-01")})
        assert g.build_frames(adapter=adapter) == {"d": 1}
        stored = [tuple(r) for r in g.store.rows(
            "SELECT universe, COUNT(*) FROM chunk_frames GROUP BY universe"
        )]
        assert stored == [("__reality__", 1)]
        assert g.build_frames(universe="work", adapter=adapter) == {"d": 1}
        assert g.store.rows("SELECT COUNT(*) FROM chunk_frames WHERE universe='work'")[0][0] == 1
    finally:
        g.shutdown()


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
