"""Tests for complementary evidence reranking, schema slimming, thinking policy, and checkpoint rollups."""

from __future__ import annotations

import json

from mcs.core.ranking import rerank_complementary
from mcs_agent.answerer import needs_reasoning
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState, Record, focus_tools
from mcs_agent.graph_tools import build_native_tools


def test_rerank_complementary_prefers_second_hop_over_duplicate_first_hop():
    query = "Did TechCrunch say Epic Games lost while Sonos won against Google?"
    candidates = [
        {"id": "epic_1", "text": "TechCrunch reported Epic Games antitrust battle with Google started today, losing Apple fight."},
        {"id": "epic_2", "text": "TechCrunch reported Epic Games antitrust battle with Google trial details and losing Apple appeal."},
        {"id": "sonos", "text": "Audio company Sonos scored a big $32.5 million legal victory against Google."},
        {"id": "noise", "text": "Black Friday headphone deals at Walmart and Target."},
    ]
    ranked = rerank_complementary(query, candidates, lambda c: c["text"], top_k=2)
    ids = [c["id"] for c in ranked]
    assert "sonos" in ids
    assert any(x.startswith("epic_") for x in ids)


def test_rerank_complementary_handles_edge_cases():
    assert rerank_complementary("alpha beta", [], lambda c: c) == []
    assert rerank_complementary("alpha beta", ["only"], lambda c: c) == ["only"]
    assert rerank_complementary("", ["a", "b"], lambda c: c, top_k=1) == ["a"]


def test_focus_tools_advertise_controls_only_on_search():
    _, base_schemas, _ = build_native_tools()
    slim = focus_tools(base_schemas)
    by_name = {t["function"]["name"]: t for t in slim}
    search_props = by_name["search"]["function"]["parameters"]["properties"]
    assert {"focus_id", "note", "keep", "done", "conclude", "pending"} <= set(search_props)
    for name, schema in by_name.items():
        if name == "search":
            continue
        props = schema["function"]["parameters"]["properties"]
        assert "focus_id" not in props, name
        assert "note" not in props, name
        assert "keep" not in props, name
        assert "done" not in props, name
    compact_len = len(json.dumps(slim, separators=(",", ":")))
    assert compact_len < 3600, f"expected slim schema < 3600 chars, got {compact_len}"


def test_needs_reasoning_structural_policy():
    simple_ctx = json.dumps({"source_refs": {"main": ["R1"]}, "pending": [], "conclusions": {}})
    assert needs_reasoning(context=simple_ctx) is False
    assert needs_reasoning(source_count=2, stage_count=1) is False
    assert needs_reasoning(source_count=3) is True
    assert needs_reasoning(stage_count=2) is True
    assert needs_reasoning(pending_count=1) is True
    assert needs_reasoning(conclusion_count=2) is True
    assert needs_reasoning(has_conflicts=True) is True
    multi_stage_ctx = json.dumps(
        {"stage_ledger": [{"stage": "doc:1"}, {"stage": "doc:2"}]}
    )
    assert needs_reasoning(context=multi_stage_ctx) is True
    cp_ctx = json.dumps(
        {"derived_checkpoints": {"items": [{"stage": "doc:1"}, {"stage": "doc:2"}]}}
    )
    assert needs_reasoning(context=cp_ctx) is True


def test_render_checkpoints_compact_vs_finalizing():
    state = QueryState(attention=Attention("Summarize the project timeline across all sessions"), checkpoint_mode="both")
    state.catalog_map = {
        f"session_{i}": {
            "doc_seq": i,
            "doc": f"session_{i}",
            "session_time": f"2024-0{i}-01",
            "time_mode": "explicit",
        }
        for i in range(1, 6)
    }
    state.checkpoints = [
        {
            "id": f"CK{i}",
            "doc": f"session_{i}",
            "sources": [f"S{'0' * 31}{i}"],
            "label": f"Stage {i}",
            "content": f"Completed milestone {i} with concrete detail {i}." * 4,
        }
        for i in range(1, 6)
    ]
    state.records["R1"] = Record("main", "search {}", "[id:E1] alpha")

    # Intermediate turn stays compact and omits when limit is tiny.
    assert state.render_checkpoints(finalizing=False, limit=1024) is None
    mid = state.render_checkpoints(finalizing=False, limit=4096)
    assert mid is not None and mid["shown"] == 5
    assert len(json.dumps(mid["items"], separators=(",", ":"))) <= 1050

    # Finalizing includes all 5 ordered stages with fuller content.
    state.finalizing = True
    fin = state.render_checkpoints(finalizing=True, limit=8000)
    assert fin is not None and fin["shown"] == 5
    assert [it["stage"] for it in fin["items"]] == ["doc:1", "doc:2", "doc:3", "doc:4", "doc:5"]
    assert "milestone 5" in fin["items"][4]["summary"]
    assert fin["items"][0]["source"].startswith("S")
    assert len(fin["items"][0]["source"]) <= 4


def test_render_checkpoints_stratifies_across_many_documents():
    """On 10+ doc corpora, pick one checkpoint per doc before taking duplicates from one doc."""
    state = QueryState(attention=Attention("Summarize architecture timeline"), checkpoint_mode="both")
    state.catalog_map = {
        f"d{i}": {"doc_seq": i, "doc": f"d{i}", "session_time": f"2024-{i:02d}-01", "time_mode": "explicit"}
        for i in range(1, 11)
    }
    state.checkpoints = []
    for i in range(1, 11):
        for j in range(1, 8):
            # Heavily skew keyword hits into d3 only.
            kw = "architecture timeline " * 3 if i == 3 else f"phase {i}"
            state.checkpoints.append(
                {
                    "id": f"CK{i}_{j}",
                    "doc": f"d{i}",
                    "sources": [f"S{i:02d}{j:02d}{'0' * 27}"],
                    "label": f"D{i} part {j}",
                    "content": f"{kw} detail {i}.{j}. " * 4,
                }
            )
    state.records["R1"] = Record("main", "search {}", "[id:E1] x")
    mid = state.render_checkpoints(finalizing=False, limit=4096)
    assert mid is not None
    assert [it["stage"] for it in mid["items"]] == [f"doc:{i}" for i in range(1, 11)]
    state.finalizing = True
    fin = state.render_checkpoints(finalizing=True, limit=8000)
    assert fin is not None
    covered_stages = {it["stage"] for it in fin["items"]}
    assert covered_stages == {f"doc:{i}" for i in range(1, 11)}


def test_render_checkpoints_modes_and_exact_packing_keeps_late_stages():
    state = QueryState(attention=Attention("Compare milestones across all sessions"))
    state.catalog_map = {
        f"d{i}": {"doc_seq": i, "doc": f"d{i}", "session_time": f"2024-{i:02d}-01", "time_mode": "explicit"}
        for i in range(1, 11)
    }
    # Long labels + timestamps ensure naive estimates would drop doc:9/doc:10 if sorted before packing.
    state.checkpoints = [
        {
            "id": f"CK{i}_{j}",
            "doc": f"d{i}",
            "sources": [f"S{i:02d}{j:02d}{'0' * 27}"],
            "label": f"Session {i} milestone {j} very long descriptive label title",
            "content": f"Detailed stage {i} chunk {j} content about architecture and milestones. " * 6,
        }
        for i in range(1, 11)
        for j in range(1, 4)
    ]
    state.records["R1"] = Record("main", "search {}", "[id:E1] x")

    # Mode 'off': neither mid-search nor finalizing.
    state.checkpoint_mode = "off"
    assert state.render_checkpoints(finalizing=False, limit=4096) is None
    assert state.render_checkpoints(finalizing=True, limit=8000) is None

    # Mode 'nav': mid-search only.
    state.checkpoint_mode = "nav"
    assert state.render_checkpoints(finalizing=False, limit=4096) is not None
    assert state.render_checkpoints(finalizing=True, limit=8000) is None

    # Mode 'final': finalizing only.
    state.checkpoint_mode = "final"
    assert state.render_checkpoints(finalizing=False, limit=4096) is None
    fin = state.render_checkpoints(finalizing=True, limit=8000)
    assert fin is not None
    assert {it["stage"] for it in fin["items"]} == {f"doc:{i}" for i in range(1, 11)}
    assert [it["stage"] for it in fin["items"]] == sorted(
        [it["stage"] for it in fin["items"]], key=lambda s: int(s.split(":")[1])
    )

    # Mode 'nav_verify': mid-search includes source handles, finalizing omits checkpoints.
    state.checkpoint_mode = "nav_verify"
    nv = state.render_checkpoints(finalizing=False, limit=4096)
    assert nv is not None and all("source" in it for it in nv["items"])
    assert state.render_checkpoints(finalizing=True, limit=8000) is None

    # Default mode is 'final': zero mid-search injection, full stratified final synthesis.
    default_state = QueryState(attention=Attention("Compare milestones"))
    assert default_state.checkpoint_mode == "final"
