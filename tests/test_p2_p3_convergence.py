"""Tests for P2 (recall paging brake & evidence-gain convergence) and P3 (stage_ledger)."""

from __future__ import annotations

import json

from mcs import Graph, RequestBudget
from mcs_agent import MemoryAgent
from mcs_agent.focus import QueryState
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.tools import ToolsetConfig
from tests.graph_helpers import provider


def test_recall_brake_blocks_runaway_paging_and_prompts_read_source(tmp_path):
    db_path = tmp_path / "brake.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        for i in range(1, 5):
            g.ingest_document(f"Stage {i} unique details here.", f"doc_{i}", chunk_chars=500)
        g.build_catalog()
        seen_tools = []
        seen_prompts = []
        read_options = []

        def fake_llm(payload):
            seen_prompts.append(payload["messages"][1]["content"])
            seen_tools.append([t["function"]["name"] for t in payload.get("tools", [])])
            read_options.append(
                next(
                    (
                        t["function"]["parameters"]["properties"]
                        for t in payload.get("tools", [])
                        if t["function"]["name"] == "read_source"
                    ),
                    {},
                )
            )
            n = len(seen_prompts)
            if n <= 4:
                return {
                    "tool_calls": [
                        {
                            "id": f"r{n}",
                            "type": "function",
                            "function": {
                                "name": "read_source",
                                "arguments": json.dumps(
                                    {"view": "segments", "offset": n - 1, "limit": 1}
                                ),
                            },
                        }
                    ]
                }
            return {"content": "Final summary."}

        agent = MemoryAgent(
            g,
            llm=provider(fake_llm),
            tools=ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS)),
            request_budget=RequestBudget(window=50000, strict=False, output=4096),
            max_turns=6,
        )
        agent.chat("summarize all stages")
        assert any("Stop paging through previews" in p for p in seen_prompts)
        # Three consecutive scans temporarily hide browsing, not verification.
        assert "view" in read_options[0]
        assert "view" not in read_options[3]
        assert "node_id" in read_options[3]
        assert "recall" not in seen_tools[3]
        assert "read_source" in seen_tools[3]
    finally:
        g.shutdown()


def test_evidence_gain_convergence_stops_after_seven_empty_search_turns(tmp_path):
    db_path = tmp_path / "conv.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        s0 = g.ingest_document("Core fact: Alice chose blue.", "doc_1", chunk_chars=500)[0]["source"]
        for i in range(6):
            g.ingest(
                f"Distractor item {i} exists.",
                doc=f"extra_{i}",
                data={
                    "entities": [{"id": "a", "name": f"Distractor item {i}", "quote": f"Distractor item {i}"}],
                    "facts": [],
                    "events": [],
                },
            )
        calls = []

        def fake_llm(payload):
            calls.append(payload)
            n = len(calls)
            if n == 1:
                return {
                    "tool_calls": [
                        {
                            "id": "rd",
                            "type": "function",
                            "function": {"name": "read_source", "arguments": json.dumps({"node_id": s0})},
                        }
                    ]
                }
            if payload.get("tools"):
                return {
                    "tool_calls": [
                        {
                            "id": f"s{n}",
                            "type": "function",
                            "function": {"name": "search", "arguments": json.dumps({"query": f"Distractor item {n - 2}"})},
                        }
                    ]
                }
            return {"content": "Alice chose blue [R1]."}

        agent = MemoryAgent(
            g,
            llm=provider(fake_llm),
            tools=ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS)),
            request_budget=RequestBudget(window=50000, strict=False, output=4096),
            max_turns=12,
        )
        reply = agent.chat("What color did Alice choose?")
        assert "blue" in reply
        # Converged around turn 9 (1 read + 7 no-evidence turns + 1 final) instead of burning all 12.
        assert len(calls) == 9
        assert any("Recent turns added no new original evidence" in c["messages"][1]["content"] for c in calls)
    finally:
        g.shutdown()


def test_stage_ledger_survives_ten_item_sliding_window(tmp_path):
    db_path = tmp_path / "ledger.db"
    g = Graph(
        db_path,
        llm=provider(lambda _p: {"content": json.dumps({"entities": [], "facts": [], "events": []})}),
        budget=RequestBudget(strict=False),
    )
    try:
        sids = []
        for i in range(1, 13):
            res = g.ingest_document(f"Stage {i} milestone marker ALPHA_{i}.", f"batch_{i}", chunk_chars=500)
            sids.append(res[0]["source"])
        g.build_catalog()
        agent = MemoryAgent(
            g,
            llm=provider(lambda _p: {"content": "ok"}),
            tools=ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS)),
            request_budget=RequestBudget(window=50000, strict=False, output=4096),
        )
        state = QueryState()
        traces = []
        for idx, sid in enumerate(sids, 1):
            state.execute(
                agent,
                {"id": f"c{idx}", "function": {"name": "read_source", "arguments": json.dumps({"node_id": sid})}},
                traces,
            )
        state.prepare_review(final=True)
        proj = json.loads(state.project(8000))
        assert "stage_ledger" in proj
        stages = [e["stage"] for e in proj["stage_ledger"]]
        # Early stages (doc:1, doc:2) remain visible even though 12 reads exceed the 10-item cap.
        assert "doc:1" in stages and "doc:2" in stages and "doc:12" in stages
        assert stages == sorted(stages, key=lambda s: int(s.split(":")[1]))
        # Single-doc query does NOT emit stage_ledger (zero overhead).
        state_one = QueryState()
        state_one.execute(
            agent,
            {"id": "one", "function": {"name": "read_source", "arguments": json.dumps({"node_id": sids[0]})}},
            traces,
        )
        assert "stage_ledger" not in json.loads(state_one.project(8000))
    finally:
        g.shutdown()
