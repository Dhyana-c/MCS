"""Tests for derived source catalog, ordered recall(), and Attention coverage ledger."""

from __future__ import annotations

import json

from mcs import Graph, RequestBudget
from mcs.core.catalog import segment_document
from mcs.core.provenance import capture
from mcs_agent import MemoryAgent
from mcs_agent.attention import Attention, compact_frame
from mcs_agent.focus import QueryState
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.tools import ToolsetConfig
from tests.graph_helpers import provider


def test_segment_document_dialogue_and_prose_modes():
    dialogue = (
        "[Time Anchor: March-03-2024] [Turn 0] User: Hello, I am starting a project.\n"
        "[Turn 1] Assistant: Great! What is the goal?\n"
        "[Turn 2] User: Launching by May 1, 2026 with Patrick advising me.\n"
    )
    segs = segment_document(dialogue)
    assert len(segs) == 3
    assert (segs[0].turn_id, segs[0].speaker, segs[0].time_mode, segs[0].session_time) == (
        0,
        "User",
        "exact",
        "2024-03-03",
    )
    assert segs[1].turn_id == 1 and segs[1].speaker == "Assistant" and segs[1].time_mode == "after"
    # Future goal date inside utterance must never corrupt session_time.
    assert segs[2].session_time == "2024-03-03" and segs[2].time_mode == "after"
    assert dialogue[segs[2].start : segs[2].end].startswith("[Turn 2] User:")

    prose = "# Overview\nFirst paragraph with enough detail to stand alone clearly.\n\nSecond section talking about design constraints and timelines."
    p_segs = segment_document(prose)
    assert len(p_segs) >= 1
    assert all(s.speaker is None and s.turn_id is None for s in p_segs)


def test_graph_catalog_merges_cross_chunk_turns_and_extends_recall(tmp_path):
    db_path = tmp_path / "catalog.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        batch1 = (
            "[Time Anchor: March-01-2024] [Turn 0] User: Talking about Patrick's early advice "
            "on interviews and preparing a calm structure.\n"
            "[Turn 1] Assistant: Sure, start with the STAR framework.\n"
            "[Turn 2] User: Later I want to revisit Patrick's workshop notes and leadership ideas "
            + ("with more context " * 10)
            + "after my sprint.\n"
        )
        batch2 = (
            "[Time Anchor: April-10-2024] [Turn 10] User: Update on sleep and Patrick check-in.\n"
            "[Turn 11] Assistant: Good progress.\n"
        )
        # Split batch1 tightly so Turn 2 spans multiple chunks while Turns 0 & 1 share chunk 0.
        g.ingest_document(batch1, "conv_batch_1", chunk_chars=140)
        g.ingest_document(batch2, "conv_batch_2", chunk_chars=2400)
        stats = g.build_catalog()
        assert stats["conv_batch_1"] == 3
        assert stats["conv_batch_2"] == 2

        # Catalog overview lists stages in natural sequence order (default asc).
        cat = g.recall(limit=10, view="catalog")
        assert "[catalog 1-2/2" in cat
        assert "[doc:1]" in cat and "conv_batch_1" in cat and "2024-03-01" in cat
        assert "[doc:2]" in cat and "conv_batch_2" in cat and "2024-04-10" in cat

        # Segments view defaults to chronological asc order when order is omitted.
        seg_page1 = g.recall(
            limit=2, offset=0, speaker="User", query="Patrick", view="segments"
        )
        assert "[segments 1-2/3" in seg_page1
        assert "T0|" in seg_page1 and "T2|" in seg_page1
        assert "[next offset=2]" in seg_page1

        seg_page2 = g.recall(
            limit=2, offset=2, order="asc", speaker="User", query="Patrick", view="segments"
        )
        assert "[segments 3-3/3" in seg_page2
        assert "T10|" in seg_page2

        # Passing an S... chunk ID as doc= resolves to its owning document cleanly.
        s0 = g.store.rows("SELECT id FROM documents WHERE doc='conv_batch_1' LIMIT 1")[0][0]
        by_chunk = g.recall(limit=5, order="asc", doc=s0, query="Patrick", view="segments")
        assert "[segments 1-2/2" in by_chunk
        assert "T0|" in by_chunk and "T2|" in by_chunk

        # Large limit respects the 2,750-char page cap so Focus projection never truncates offsets.
        capped = g.recall(limit=50, order="asc", view="segments")
        assert len(capped) <= 2800

        # Legacy default chunks view supports offset pagination + asc/desc ordering.
        c_desc = g.recall(limit=1, offset=0, order="desc")
        c_desc_next = g.recall(limit=1, offset=1, order="desc")
        assert "[next offset=1]" in c_desc
        assert c_desc != c_desc_next

        # doc_meta_for maps chunk IDs back to catalog doc_seq/total_docs.
        with capture() as obs:
            s0 = g.store.rows("SELECT id FROM documents WHERE doc='conv_batch_1' LIMIT 1")[0][0]
            g.read_source(s0)
        assert obs.spans
        meta = g.doc_meta_for([s0])
        assert meta[s0]["doc_seq"] == 1 and meta[s0]["total_docs"] == 2
    finally:
        g.shutdown()

    # Legacy DB without source_docs/source_segments still handles recall gracefully.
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
    assert att.record_doc_meta(
        "R2",
        {"S1": {"doc": "batch_1", "doc_seq": 1, "total_docs": 4}},
        is_read=True,
    ) is False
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
    # catalog discovery must NOT clear docs_unseen (no body text read/scanned yet).
    assert cov == {
        "docs_read": [1, 3],
        "docs_total": 4,
        "docs_scanned": [2],
        "docs_discovered": [4],
        "docs_unseen": [4],
        "read_chunks": 2,
    }
    att.mark_ref_state("R1", "consolidated")
    assert att.coverage_summary()["consolidated_refs"] == 1
    assert json.dumps(cov)


def test_read_source_seg_reads_full_cross_chunk_utterance_and_auto_advances(tmp_path):
    db_path = tmp_path / "seg_auto.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        long_turn = (
            "[Time Anchor: March-01-2024] [Turn 0] User: First utterance start "
            + ("details " * 25)
            + "END_MARKER_ONE.\n"
            "[Turn 1] Assistant: Reply one.\n"
            "[Turn 2] User: Second utterance about Patrick.\n"
            "[Turn 3] Assistant: Reply two.\n"
        )
        g.ingest_document(long_turn, "chat_batch_1", chunk_chars=140)
        g.build_catalog()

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

        # Repeating the exact same offset=0 request auto-advances past seen segments.
        state.execute(agent, call1, traces)
        assert "[auto-advanced past 2 duplicate segments]" in state.records["R2"].text
        assert "[seg:1.3]" in state.records["R2"].text
        # Catalog discovery does not mark docs_scanned.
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

        # Review projection exposes structured evidence_lanes.
        state.prepare_review(final=True)
        proj = json.loads(state.project(8000))
        assert "evidence_lanes" in proj
        assert "previews" in proj["evidence_lanes"]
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
