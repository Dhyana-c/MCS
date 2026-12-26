"""Tests for lossless QueryCodec, seg: span provenance, read_source dedup, and docs_unseen."""

from __future__ import annotations

import json

from mcs import Graph, RequestBudget
from mcs.core.adapters import SourceUnit
from mcs.core.provenance import capture
from mcs_agent import MemoryAgent
from mcs_agent.codec import QueryCodec
from mcs_agent.focus import QueryState
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.tools import ToolsetConfig
from tests.graph_helpers import provider


def test_query_codec_round_trips_ids_and_strips_verbose_metadata():
    codec = QueryCodec()
    s_real = "S" + "a" * 32
    e_real = "E" + "b" * 32
    f_real = "F" + "c" * 32
    sg_real = "GSEG" + "1" * 16
    raw = (
        f"[id:{s_real}] "
        + json.dumps(
            {
                "source": s_real,
                "evidence_kind": "document",
                "source_runs": ["r" * 32],
                "document": "session_1",
                "version": "",
                "chunk": "2",
                "original": "d" * 32,
                "coordinates": "document",
                "hash": "e" * 64,
                "start": 100,
                "end": 220,
                "quote_hash": "f" * 64,
                "view_coordinates": "chunk",
                "view_start": 0,
                "view_end": 120,
                "frame": "[frame: time=exact(2024-03-15)]",
                "next_start": 120,
            }
        )
        + f"\nEntity [id:{e_real}] linked to [id:{f_real}] and {sg_real}."
    )
    compacted = codec.compact_text(raw)
    assert s_real not in compacted and e_real not in compacted and f_real not in compacted
    assert "quote_hash" not in compacted and "source_runs" not in compacted
    assert "[id:S1 | doc=session_1 | chunk=2 | 0-120 | frame: time=exact(2024-03-15) | next=120]" in compacted
    assert "[id:E1]" in compacted and "[id:F1]" in compacted and "SG1" in compacted

    # ID-bearing tool args expand back to exact real IDs; free-text fields stay untouched.
    args = codec.expand_args(
        {
            "node_id": "S1",
            "exclude": ["E1", "F1"],
            "query": "compare E1 and S1",
            "note": "keep S1 in note",
        }
    )
    assert args["node_id"] == s_real
    assert args["exclude"] == [e_real, f_real]
    assert args["query"] == "compare E1 and S1"
    assert args["note"] == "keep S1 in note"

    # Citations restore inside [id:...] without touching [R1].
    assert codec.expand_text("See [R1] and [id:E1].") == f"See [R1] and [id:{e_real}]."


def test_read_source_seg_records_document_span_provenance(tmp_path):
    class _LineAdapter:
        def segment(self, text: str) -> list[SourceUnit]:
            p = text.index("SECOND:")
            return [SourceUnit(0, p, role="A"), SourceUnit(p, len(text), role="B")]

    db_path = tmp_path / "seg_span.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        body = "FIRST: " + ("alpha " * 30) + "MID.\nSECOND: " + ("beta " * 30) + "END."
        g.ingest_document(body, "doc_1", chunk_chars=120)
        g.build_catalog(adapter=_LineAdapter())

        with capture() as obs:
            text = g.read_source("seg:1.1")
        assert "FIRST:" in text and "MID." in text
        assert obs.spans, "seg: read must record an exact provenance span"
        sp = obs.spans[0]
        assert sp["coordinates"] == "document" and sp["document"] == "doc_1"
        assert text[sp["offset"] : sp["offset"] + (sp["end"] - sp["start"])] == body[sp["start"] : sp["end"]]
        assert len(obs.ids) >= 2
    finally:
        g.shutdown()


def test_read_source_cache_and_overlap_dedup_keep_restore_lossless(tmp_path):
    db_path = tmp_path / "dedup.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        body = ("Part one details. " * 20) + "UNIQUE_MARKER_END."
        g.ingest_document(body, "doc_a", chunk_chars=200)
        chunks = [r[0] for r in g.store.rows("SELECT id FROM documents ORDER BY CAST(chunk AS INT)")]
        s0 = chunks[0]
        agent = MemoryAgent(
            g,
            llm=provider(lambda _p: {"content": "ok"}),
            tools=ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS)),
            request_budget=RequestBudget(window=50000, strict=False, output=4096),
        )
        state = QueryState()
        traces = []

        # First read: full text visible, shortened handle in projection.
        state.execute(
            agent,
            {"id": "c1", "function": {"name": "read_source", "arguments": json.dumps({"node_id": s0})}},
            traces,
        )
        assert "Part one details." in state.records["R1"].text
        proj1 = state.project(8000)
        assert s0 not in proj1 and "S1" in proj1

        # Exact repeat using short handle S1: cache hit returns short pointer & does NOT reset stalled.
        state.stalled = 1
        state.execute(
            agent,
            {"id": "c2", "function": {"name": "read_source", "arguments": json.dumps({"node_id": "S1"})}},
            traces,
        )
        assert "already read verbatim in R1" in state.records["R2"].preview()
        assert state.stalled == 1

        # restore(R1) still returns the full uncompressed original text with real ID.
        restored = state.restore({"ref": "R1"}, g.verify_source)
        assert "Part one details." in restored and s0 in restored

        # Reading full doc_a via scope='document' overlaps chunk 0 -> emits only delta beyond chunk 0!
        g.store.rows("SELECT 1 FROM originals")
        state.execute(
            agent,
            {
                "id": "c3",
                "function": {
                    "name": "read_source",
                    "arguments": json.dumps({"node_id": "S1", "scope": "document"}),
                },
            },
            traces,
        )
        # Note: R1 had no original-level evidence row when called without scope, so attach an
        # evidence entity to verify chunk->document absolute overlap explicitly.
        ev_res = g.ingest(
            body,
            doc="doc_b",
            chunk="0",
            data={
                "entities": [{"id": "a", "name": "Part one", "quote": "Part one details."}],
                "facts": [],
                "events": [],
            },
        )
        s_b = ev_res["source"]
        e_b = ev_res["entities"]["a"]
        state2 = QueryState()
        state2.execute(
            agent,
            {"id": "d1", "function": {"name": "read_source", "arguments": json.dumps({"node_id": s_b})}},
            traces,
        )
        state2.execute(
            agent,
            {
                "id": "d2",
                "function": {
                    "name": "read_source",
                    "arguments": json.dumps({"node_id": e_b, "scope": "document"}),
                },
            },
            traces,
        )
        # Single-chunk doc_b is 100% covered by R1, so d2 collapses to a short pointer.
        assert "already read verbatim in R1" in state2.records["R2"].preview()
        assert "UNIQUE_MARKER_END." in state2.records["R2"].text
    finally:
        g.shutdown()


def test_docs_unseen_hint_triggers_when_stalled_at_two(tmp_path):
    db_path = tmp_path / "unseen.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        g.ingest_document("First doc alpha.", "doc_1", chunk_chars=500)
        g.ingest_document("Second doc beta.", "doc_2", chunk_chars=500)
        g.build_catalog()
        prompts_seen = []

        def fake_llm(payload):
            text = payload["messages"][1]["content"]
            prompts_seen.append(text)
            if len(prompts_seen) == 1:
                return {
                    "tool_calls": [
                        {
                            "id": "t1",
                            "type": "function",
                            "function": {"name": "recall", "arguments": json.dumps({"view": "catalog"})},
                        }
                    ]
                }
            if len(prompts_seen) in (2, 3):
                return {
                    "tool_calls": [
                        {
                            "id": f"t{len(prompts_seen)}",
                            "type": "function",
                            "function": {"name": "recall", "arguments": json.dumps({"view": "catalog"})},
                        }
                    ]
                }
            return {"content": "Done."}

        agent = MemoryAgent(
            g,
            llm=provider(fake_llm),
            tools=ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS)),
            request_budget=RequestBudget(window=50000, strict=False, output=4096),
            max_turns=5,
        )
        agent.chat("summarize both docs")
        assert any("Unread document stages remain:" in p for p in prompts_seen), prompts_seen
    finally:
        g.shutdown()
