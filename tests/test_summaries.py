"""Tests for derived L2 G->F hub summaries and drill-down via associate()."""

from __future__ import annotations

import json

import numpy as np

from mcs import Graph, RequestBudget
from mcs.core.summaries import cluster_facts
from mcs_agent.answerer import ANSWER_SYSTEM_PROMPT
from tests.graph_helpers import counter, provider


def test_cluster_facts_splits_oversized_and_preserves_all_ids():
    rng = np.random.default_rng(0)
    ids = [f"F{i}" for i in range(40)]
    vmap = {fid: rng.normal(size=16).astype(np.float32) for fid in ids[:36]}
    groups = cluster_facts(ids, vmap, target_k=4, max_group=10, min_group=3)
    flat = [fid for grp in groups for fid in grp]
    assert sorted(flat) == sorted(ids)
    assert all(len(grp) <= 10 for grp in groups)


def test_hub_summaries_preserve_bipartite_graph_and_support_drilldown(tmp_path):
    db_path = tmp_path / "hub.db"
    calls = []

    def complete(payload):
        calls.append(payload)
        idx = len(calls)
        if idx == 1:
            return {
                "content": json.dumps(
                    {"label": "Travel Plans", "summary": "Flights and hotel bookings."}
                )
            }
        return {
            "content": json.dumps(
                {"label": "Budget Planning", "summary": "Monthly savings and expense tracking."}
            )
        }

    g = Graph(
        db_path,
        llm=provider(complete),
        budget=RequestBudget(counter=counter),
        view_bytes=1200,
    )
    try:
        facts = [
            {
                "text": f"User recorded fact number {i} about budgeting and schedule planning.",
                "refs": ["u"],
                "quote": f"Fact {i}.",
            }
            for i in range(18)
        ]
        res = g.ingest(
            " ".join(f"Fact {i}." for i in range(18)),
            data={"entities": [{"id": "u", "name": "User", "quote": "Fact 0."}], "facts": facts, "events": []},
        )
        user_id = res["entities"]["u"]
        nodes_before = g.store.rows("SELECT COUNT(*) FROM nodes")[0][0]
        fe_before = g.store.rows("SELECT COUNT(*) FROM fact_entities")[0][0]
        adj_before = g.store.rows("SELECT COUNT(*) FROM adjacency")[0][0]

        rep = g.summarize_hubs([user_id], target_k=3, max_group=8, min_group=2, min_facts=12)
        assert rep[user_id]["facts"] == 18
        assert rep[user_id]["groups"] >= 2
        assert calls
        # Underlying bipartite graph invariants are untouched.
        assert g.store.rows("SELECT COUNT(*) FROM nodes")[0][0] == nodes_before
        assert g.store.rows("SELECT COUNT(*) FROM fact_entities")[0][0] == fe_before
        assert g.store.rows("SELECT COUNT(*) FROM adjacency")[0][0] == adj_before

        overview = g.associate(user_id)
        assert "[id:G" in overview
        assert "L2 summary groups for large hub" in overview
        gid = next(
            line.split("]", 1)[0][4:]
            for line in overview.splitlines()
            if line.startswith("[id:G")
        )
        expanded = g.associate(gid)
        assert expanded.startswith(f"[id:{gid}] summary(center={user_id})")
        assert "[id:F" in expanded

        # query=... keeps the ranked L2 G... map visible and appends top matching F... leads.
        focused = g.associate(user_id, query="budget savings")
        assert "[id:G" in focused
        assert "L2 summary groups ranked by query" in focused
        focused_g = [line for line in focused.splitlines() if line.startswith("[id:G")]
        assert "Budget Planning" in focused_g[0]
        assert "[top matching facts]" in focused
        assert "[id:F" in focused

        # complete=True returns raw unfolded links.
        raw = g.associate(user_id, complete=True)
        assert "[id:G" not in raw
        assert "[id:F" in raw
    finally:
        g.shutdown()

    # Reopening readonly preserves L2 overview and drill-down.
    ro = Graph(db_path, readonly=True, budget=RequestBudget(strict=False), view_bytes=1200)
    try:
        assert "[id:G" in ro.associate(user_id)
    finally:
        ro.shutdown()


def test_readonly_legacy_db_without_summaries_table_works(tmp_path):
    db_path = tmp_path / "legacy_native.db"
    g = Graph(db_path, view_bytes=1200)
    try:
        r = g.ingest(
            "Alice works.",
            data={
                "entities": [{"id": "a", "name": "Alice", "quote": "Alice"}],
                "facts": [{"text": "Alice works.", "refs": ["a"], "quote": "Alice works."}],
                "events": [],
            },
        )
        alice = r["entities"]["a"]
        with g.store.write() as db:
            db.execute("DROP TABLE summary_members")
            db.execute("DROP TABLE summaries")
    finally:
        g.shutdown()

    ro = Graph(db_path, readonly=True, budget=RequestBudget(strict=False))
    try:
        out = ro.associate(alice)
        assert "Alice works." in out
    finally:
        ro.shutdown()


def test_answerer_prompt_abstains_instead_of_substituting_neighbors():
    assert "abstain plainly on that requested item first" in ANSWER_SYSTEM_PROMPT
    assert "do not substitute related neighbor facts" in ANSWER_SYSTEM_PROMPT
    assert "give the best-supported ordered answer or summary directly first" in ANSWER_SYSTEM_PROMPT
