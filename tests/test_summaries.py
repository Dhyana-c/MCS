"""Tests for derived L2 G->F hub summaries and drill-down via associate()."""

from __future__ import annotations

import json

import numpy as np

from mcs import Graph, RequestBudget
from mcs.core.summaries import cluster_facts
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
            "User log. " + " ".join(f"Fact {i}." for i in range(18)),
            data={
                "entities": [{"id": "u", "name": "User", "quote": "User log."}],
                "facts": facts,
                "events": [],
            },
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


def test_model_decided_checkpoints_stay_in_summaries_table(tmp_path):
    db_path = tmp_path / "ckpt.db"
    calls = []

    def complete(payload):
        calls.append(json.loads(payload["messages"][1]["content"]))
        idx = len(calls)
        if idx == 1:
            return {
                "content": json.dumps(
                    {
                        "save": False,
                        "label": "Early draft",
                        "summary": "Initial context.",
                        "rolling": "Carried Alice budget kickoff.",
                    }
                )
            }
        return {
            "content": json.dumps(
                {
                    "save": True,
                    "label": "Budget Milestone",
                    "summary": "Alice set $5,000 goal and approved Q2 launch.",
                    "rolling": "Budget finalized.",
                }
            )
        }

    g = Graph(
        db_path,
        llm=provider(complete),
        budget=RequestBudget(counter=counter),
    )
    try:
        empty = {"entities": [], "facts": [], "events": []}
        s0 = g.ingest("Alice kicked off budget planning " + ("x " * 350), doc="d1", chunk="0", data=empty)["source"]
        s1 = g.ingest("Alice set $5,000 goal and approved Q2 launch " + ("y " * 350), doc="d1", chunk="1", data=empty)["source"]
        docs_before = g.store.rows("SELECT id, body FROM documents ORDER BY id")
        nodes_before = g.store.rows("SELECT COUNT(*) FROM nodes")[0][0]
        ev_before = g.store.rows("SELECT COUNT(*) FROM evidence")[0][0]

        rep = g.build_checkpoints(chunk_batch_chars=600, max_span_chars=5000, model_fp="stub-model")
        assert rep["d1"] == {"chunks": 2, "batches": 2, "saved": 1}
        assert len(calls) == 2
        assert calls[1]["previous_rolling"] == "Carried Alice budget kickoff."

        cps = g.checkpoints(doc="d1")
        assert len(cps) == 1
        assert cps[0]["label"] == "Budget Milestone"
        assert cps[0]["sources"] == [s0, s1]
        assert cps[0]["model_fp"] == "stub-model"

        # Hard redline: originals/documents/nodes/evidence remain untouched.
        assert g.store.rows("SELECT id, body FROM documents ORDER BY id") == docs_before
        assert g.store.rows("SELECT COUNT(*) FROM nodes")[0][0] == nodes_before
        assert g.store.rows("SELECT COUNT(*) FROM evidence")[0][0] == ev_before

        # Catalog surfaces checkpoint as derived navigation lead.
        g.build_catalog()
        cat = g.recall(view="catalog")
        assert "[derived checkpoint " in cat and "Budget Milestone" in cat
    finally:
        g.shutdown()


def test_legacy_summaries_table_migrates_preserving_hub_rows(tmp_path):
    db_path = tmp_path / "legacy_sum.db"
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
        fact = r["facts"][0]
        with g.store.write() as db:
            db.execute("DROP TABLE summary_members")
            db.execute("DROP TABLE summaries")
            db.execute("""
                CREATE TABLE summaries(
                    id TEXT PRIMARY KEY,
                    universe TEXT NOT NULL,
                    center TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
                    level INTEGER NOT NULL DEFAULT 2,
                    label TEXT NOT NULL,
                    content TEXT NOT NULL,
                    dirty INTEGER NOT NULL DEFAULT 0,
                    updated TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("CREATE INDEX summaries_by_center ON summaries(center)")
            db.execute("""
                CREATE TABLE summary_members(
                    summary TEXT NOT NULL REFERENCES summaries(id) ON DELETE CASCADE,
                    member TEXT NOT NULL,
                    PRIMARY KEY(summary, member)
                )
            """)
            db.execute(
                "INSERT INTO summaries(id, universe, center, level, label, content, dirty) "
                "VALUES('G_old', '__reality__', ?, 2, 'Old Hub', 'Legacy summary.', 0)",
                (alice,),
            )
            db.execute("INSERT INTO summary_members VALUES('G_old', ?)", (fact,))
    finally:
        g.shutdown()

    # Reopen rw -> migrates atomically preserving hub rows and summary_members.
    g2 = Graph(db_path, budget=RequestBudget(strict=False))
    try:
        cols = {r[1]: r for r in g2.store.rows("PRAGMA table_info(summaries)")}
        assert "scope" in cols and "covers_json" in cols and "model_fp" in cols
        assert cols["center"][3] == 0  # nullable
        rows = g2.store.rows("SELECT id, scope, label FROM summaries")
        assert [tuple(x) for x in rows] == [("G_old", "hub", "Old Hub")]
        mem = g2.store.rows("SELECT summary, member FROM summary_members")
        assert [tuple(x) for x in mem] == [("G_old", fact)]
        # Verify FK integrity after migration.
        assert g2.store.rows("PRAGMA foreign_key_check") == []
    finally:
        g2.shutdown()


def test_build_checkpoints_scopes_budget_per_batch(tmp_path):
    """Multi-batch checkpoint builds must not trip the single-query cumulative budget cap."""
    db_path = tmp_path / "budget_scope.db"
    calls = []

    def complete(payload, _tools=None):
        data = json.loads(payload["messages"][1]["content"])
        calls.append(data["doc"])
        return {
            "content": json.dumps(
                {
                    "save": True,
                    "label": f"Stage {len(calls)}",
                    "summary": f"Summary for {data['doc']}",
                    "rolling": f"Rolling {len(calls)}",
                }
            ),
            "tool_calls": [],
        }

    # Each call costs 500 + 256 = 756 tokens; total=1200 fits only 1 call per scope.
    budget = RequestBudget(window=8000, output=256, margin=64, total=1200, counter=lambda _p: 500)
    g = Graph(db_path, llm=provider(complete), budget=budget)
    try:
        empty = {"entities": [], "facts": [], "events": []}
        for i in range(4):
            g.ingest(f"Document {i} body text " + ("z " * 100), doc=f"d{i}", chunk="0", data=empty)
        g.build_checkpoints(chunk_batch_chars=1000, max_span_chars=2000, model_fp="stub")
        cps = g.checkpoints()
        assert len(calls) == 4
        assert len(cps) == 4
        assert [c["label"] for c in cps] == ["Stage 1", "Stage 2", "Stage 3", "Stage 4"]
    finally:
        g.shutdown()
