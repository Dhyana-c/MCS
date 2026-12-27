"""Tests for derived source catalog, ordered recall(), and Attention coverage ledger."""

from __future__ import annotations

import json
import re

from mcs import Graph, RequestBudget
from mcs.core.adapters import SourceUnit, make_preview, reconstruct_document
from mcs.core.catalog import segment_document
from mcs.core.provenance import capture
from mcs.stores.graph_store import REALITY
from mcs_agent import MemoryAgent
from mcs_agent.attention import Attention, compact_frame
from mcs_agent.focus import QueryState
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.tools import ToolsetConfig
from tests.graph_helpers import provider


class _MarkerAdapter:
    """Minimal custom adapter proving core catalog stays decoupled from any fixed format."""

    _LINE = re.compile(r"^\[(\d+)\]\s*(?:@(\d{4}-\d{2}-\d{2})\s+)?([A-Za-z]+):\s*", re.M)

    def segment(self, text: str) -> list[SourceUnit]:
        matches = list(self._LINE.finditer(text))
        if not matches:
            return []
        units: list[SourceUnit] = []
        for i, m in enumerate(matches):
            start = m.start()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            units.append(
                SourceUnit(
                    start=start,
                    end=end,
                    role=m.group(3),
                    seq_id=int(m.group(1)),
                    anchor_time=m.group(2),
                    preview=make_preview(text[m.end() : end]),
                )
            )
        return units


def test_segment_document_generic_and_custom_adapter():
    prose = (
        "# Overview\nFirst paragraph with enough detail to stand alone clearly.\n\n"
        "Second section talking about design constraints and timelines."
    )
    p_segs = segment_document(prose)
    assert len(p_segs) >= 1
    assert all(s.speaker is None and s.turn_id is None for s in p_segs)

    custom = (
        "[0] @2024-03-03 Alice: Hello, I am starting a project.\n"
        "[1] Bob: Great! What is the goal?\n"
        "[2] Alice: Launching by May 1, 2026 with Priya advising me.\n"
    )
    segs = segment_document(custom, adapter=_MarkerAdapter())
    assert len(segs) == 3
    assert (segs[0].turn_id, segs[0].speaker, segs[0].time_mode, segs[0].session_time) == (
        0,
        "Alice",
        "exact",
        "2024-03-03",
    )
    assert segs[1].turn_id == 1 and segs[1].speaker == "Bob" and segs[1].time_mode == "after"
    # Future date inside body prose never corrupts session_time.
    assert segs[2].session_time == "2024-03-03" and segs[2].time_mode == "after"


def test_segment_document_derives_time_like_the_frame_stack():
    class _Units:
        def segment(self, text: str) -> list[SourceUnit]:
            return [
                SourceUnit(0, 5, anchor_time="2024-05-01"),
                SourceUnit(5, 10, anchor_time="2024-03-01"),
                SourceUnit(10, 15),
                SourceUnit(15, 20, anchor_time="2024-06-01", depth=1),
                SourceUnit(20, 25),
            ]

    segs = segment_document("x" * 25, adapter=_Units())
    # A backward or nested anchor labels only its own unit; the mainline never rewinds.
    assert [(s.time_mode, s.session_time) for s in segs] == [
        ("exact", "2024-05-01"),
        ("exact", "2024-03-01"),
        ("after", "2024-05-01"),
        ("exact", "2024-06-01"),
        ("after", "2024-05-01"),
    ]


def test_reconstruct_document_orders_chunks_and_keeps_one_coordinate_space(tmp_path):
    g = Graph(str(tmp_path / "order.db"), budget=RequestBudget(strict=False))
    try:
        empty = {"entities": [], "facts": [], "events": []}
        for name, body in (("part_10", "late "), ("part_2", "early "), ("part_1", "first ")):
            g.ingest(body, doc="loose", chunk=name, data=empty)
        _oid, _title, text, spans = reconstruct_document(g.store, REALITY, "loose")
        # Chunk names order numerically and positions count over the rebuilt text.
        assert text == "first early late "
        assert [(start, end) for _sid, start, end in spans] == [(0, 6), (6, 12), (12, 17)]

        g.writer.ask = lambda *args: dict(entities=[], facts=[], events=[])
        g.ingest_document("abcdefgh", "versioned", chunk_chars=4)
        g.ingest("tail", doc="versioned", chunk=" loose", data=empty)
        _oid, _title, text, spans = reconstruct_document(g.store, REALITY, "versioned")
        # One chunk without a position sends the whole document to concatenation coordinates.
        assert text == "abcd" + "efgh" + "tail"
        assert [(start, end) for _sid, start, end in spans] == [(0, 4), (4, 8), (8, 12)]
    finally:
        g.shutdown()


def test_graph_catalog_merges_cross_chunk_segments_and_extends_recall(tmp_path):
    db_path = tmp_path / "catalog.db"
    adapter = _MarkerAdapter()
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        batch1 = (
            "[0] @2024-03-01 Alice: Talking about Priya's early advice "
            "on interviews and preparing a calm structure.\n"
            "[1] Bob: Sure, start with the STAR framework.\n"
            "[2] Alice: Later I want to revisit Priya's workshop notes and leadership ideas "
            + ("with more context " * 10)
            + "after my sprint.\n"
        )
        batch2 = (
            "[10] @2024-04-10 Alice: Update on sleep and Priya check-in.\n"
            "[11] Bob: Good progress.\n"
        )
        g.ingest_document(batch1, "conv_batch_1", chunk_chars=140)
        g.ingest_document(batch2, "conv_batch_2", chunk_chars=2400)
        stats = g.build_catalog(adapter=adapter)
        assert stats["conv_batch_1"] == 3
        assert stats["conv_batch_2"] == 2

        cat = g.recall(limit=10, view="catalog")
        assert "[catalog 1-2/2" in cat
        assert "[doc:1]" in cat and "conv_batch_1" in cat and "2024-03-01" in cat
        assert "[doc:2]" in cat and "conv_batch_2" in cat and "2024-04-10" in cat
        assert "speaker='User'" not in cat

        seg_page1 = g.recall(
            limit=2, offset=0, speaker="Alice", query="Priya", view="segments"
        )
        assert "[segments 1-2/3" in seg_page1
        assert "#0|" in seg_page1 and "#2|" in seg_page1
        assert "[next offset=2]" in seg_page1

        seg_page2 = g.recall(
            limit=2, offset=2, order="asc", speaker="Alice", query="Priya", view="segments"
        )
        assert "[segments 3-3/3" in seg_page2
        assert "#10|" in seg_page2

        s0 = g.store.rows("SELECT id FROM documents WHERE doc='conv_batch_1' LIMIT 1")[0][0]
        by_chunk = g.recall(limit=5, order="asc", doc=s0, query="Priya", view="segments")
        assert "[segments 1-2/2" in by_chunk
        assert "#0|" in by_chunk and "#2|" in by_chunk

        capped = g.recall(limit=50, order="asc", view="segments")
        assert len(capped) <= 2800

        c_desc = g.recall(limit=1, offset=0, order="desc")
        c_desc_next = g.recall(limit=1, offset=1, order="desc")
        assert "[next offset=1]" in c_desc
        assert c_desc != c_desc_next

        with capture() as obs:
            s0 = g.store.rows("SELECT id FROM documents WHERE doc='conv_batch_1' LIMIT 1")[0][0]
            g.read_source(s0)
        assert obs.spans
        meta = g.doc_meta_for([s0])
        assert meta[s0]["doc_seq"] == 1 and meta[s0]["total_docs"] == 2
    finally:
        g.shutdown()

    rw = Graph(db_path, budget=RequestBudget(strict=False))
    try:
        with rw.store.write() as db:
            db.execute("DROP TABLE source_segments")
            db.execute("DROP TABLE source_docs")
    finally:
        rw.shutdown()

    ro = Graph(db_path, readonly=True, budget=RequestBudget(strict=False))
    try:
        assert "not built" in ro.recall(view="catalog")
        assert "not built" in ro.recall(view="segments")
        assert ro.doc_meta_for([s0]) == {}
        assert ro.recall(limit=2)
    finally:
        ro.shutdown()


def test_attention_coverage_ledger_and_compact_frame_doc_seq():
    att = Attention(question="walk through all stages")
    gained = att.record_doc_meta(
        "R1",
        {"S1": {"doc": "batch_1", "doc_seq": 1, "total_docs": 4}},
        is_read=True,
    )
    assert gained is True
    assert (
        att.record_doc_meta(
            "R2",
            {"S1": {"doc": "batch_1", "doc_seq": 1, "total_docs": 4}},
            is_read=True,
        )
        is False
    )
    att.record_doc_meta(
        "R3",
        {"S2": {"doc": "batch_3", "doc_seq": 3, "total_docs": 4}},
        is_read=True,
    )
    att.record_doc_meta(
        "R4",
        {"S3": {"doc": "batch_2", "doc_seq": 2, "total_docs": 4}},
        is_scanned=True,
    )
    att.record_doc_meta(
        "R5",
        {"S4": {"doc": "batch_4", "doc_seq": 4, "total_docs": 4}},
        is_discovered=True,
    )
    cov = att.coverage_summary()
    assert cov == {
        "docs_read": [1, 3],
        "docs_total": 4,
        "docs_scanned": [2],
        "docs_discovered": [4],
        "docs_unseen": [4],
        "docs_unseen_count": 1,
        "read_chunks": 2,
    }
    att.mark_ref_state("R1", "consolidated")
    assert att.coverage_summary()["consolidated_refs"] == 1
    assert json.dumps(cov)


def test_read_source_seg_auto_advance_and_generic_evidence_lanes(tmp_path):
    db_path = tmp_path / "seg_auto.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        long_doc = (
            "[0] @2024-03-01 Alice: First utterance start "
            + ("details " * 25)
            + "END_MARKER_ONE.\n"
            "[1] Bob: Reply one.\n"
            "[2] Alice: Second utterance about Priya.\n"
            "[3] Bob: Reply two.\n"
        )
        g.ingest_document(long_doc, "chat_batch_1", chunk_chars=140)
        g.build_catalog(adapter=_MarkerAdapter())

        full = g.read_source("seg:1.1")
        assert "First utterance start" in full and "END_MARKER_ONE." in full

        agent = MemoryAgent(
            g,
            llm=provider(lambda _p: {"content": "ok"}),
            tools=ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS)),
            request_budget=RequestBudget(window=50000, strict=False, output=4096),
        )
        state = QueryState()
        traces = []
        call1 = {
            "id": "c1",
            "function": {
                "name": "recall",
                "arguments": json.dumps({"view": "segments", "limit": 2, "offset": 0}),
            },
        }
        state.execute(agent, call1, traces)
        assert "[seg:1.1]" in state.records["R1"].text
        assert "[seg:1.2]" in state.records["R1"].text

        state.execute(agent, call1, traces)
        assert "[auto-advanced past 2 duplicate segments]" in state.records["R2"].text
        assert "[seg:1.3]" in state.records["R2"].text
        # The record keeps the offset the model asked for; the hop is noted and traced on its own.
        assert '"offset": 0' in state.records["R2"].label
        assert "[auto-advanced 1 page(s)]" in state.records["R2"].label
        assert [t.tool_name for t in traces] == ["recall", "recall", "recall"]

        call_read = {
            "id": "c_read",
            "function": {"name": "read_source", "arguments": json.dumps({"source_id": "seg:1.1"})},
        }
        state.execute(agent, call_read, traces)

        call_cat = {
            "id": "c2",
            "function": {"name": "recall", "arguments": json.dumps({"view": "catalog"})},
        }
        state.execute(agent, call_cat, traces)
        assert "docs_unseen" not in (state.attention.coverage_summary() or {})
        state2 = QueryState()
        state2.execute(agent, call_cat, traces)
        cov_only_cat = state2.attention.coverage_summary()
        assert cov_only_cat["docs_discovered"] == [1]
        assert cov_only_cat["docs_unseen"] == [1]
        assert "docs_scanned" not in cov_only_cat

        state.prepare_review(final=True)
        proj = json.loads(state.project(8000))
        assert "evidence_lanes" in proj
        assert "originals" in proj["evidence_lanes"]
        assert "previews" in proj["evidence_lanes"]
        assert "user_originals" not in proj["evidence_lanes"]
        assert "assistant_originals" not in proj["evidence_lanes"]
    finally:
        g.shutdown()
    tag = compact_frame(
        {
            "doc": "batch_3",
            "seq": 7,
            "time_mode": "after",
            "time_value": "2024-04-10",
            "place_mode": "unknown",
            "depth": 1,
        }
    )
    assert "d=1 batch_3#7 time=after(2024-04-10) place=unknown" == tag
