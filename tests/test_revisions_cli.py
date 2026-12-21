"""Tests for host-native revise boundaries and keyless `mcs revisions` CLI."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs_agent.host_session import HostSessionManager
from mcs_cli import main as cli_main
from tests.graph_helpers import company


def _seed_wrong_fact(db: Path) -> tuple[str, str]:
    g = Graph(db, llm=None, budget=RequestBudget(strict=False))
    try:
        text, data = company()
        data["facts"][0]["text"] = "研发部不属于公司甲"
        res = g.ingest(text, data=data, bindings={})
        return res["facts"][0], res["source"]
    finally:
        g.shutdown()


def test_host_revise_requires_live_read_source_and_never_self_approves(tmp_path: Path):
    db = tmp_path / "rev.db"
    fact_id, _ = _seed_wrong_fact(db)
    g = Graph(db, llm=None, budget=RequestBudget(strict=False))
    try:
        mgr = HostSessionManager(g, allow_revise=True)
        # Missing read_source / raw S... rejected.
        bad1 = mgr.call_tool(
            "revise",
            {
                "target": fact_id,
                "operation": "correct",
                "replacement": {"text": "研发部属于公司甲"},
                "evidence": ["R1"],
                "reason": "fix",
            },
        )
        assert bad1["status"] == "error"

        # Self-approval field rejected by strict validator.
        read = mgr.call_tool("read_source", {"node_id": fact_id, "scope": "quote"})
        assert read["status"] == "ok"
        tid = read["task_id"]
        bad_self = mgr.call_tool(
            "revise",
            {
                "task_id": tid,
                "target": fact_id,
                "operation": "correct",
                "replacement": {"text": "研发部属于公司甲"},
                "evidence": [read["ref"]],
                "reason": "fix",
                "approved": True,
            },
        )
        assert bad_self["status"] == "error"

        # Cross-task R1 rejected.
        other = mgr.call_tool("search", {"query": "研发部"})
        bad_cross = mgr.call_tool(
            "revise",
            {
                "task_id": other["task_id"],
                "target": fact_id,
                "operation": "correct",
                "replacement": {"text": "研发部属于公司甲"},
                "evidence": [read["ref"]],
                "reason": "fix",
            },
        )
        assert bad_cross["status"] == "error"

        # Valid same-task read_source creates pending proposal without changing fact.
        prop = mgr.call_tool(
            "revise",
            {
                "task_id": tid,
                "target": fact_id,
                "operation": "correct",
                "replacement": {"text": "研发部属于公司甲"},
                "evidence": [read["ref"]],
                "reason": "多出否定",
            },
        )
        assert prop["status"] == "pending" and prop["content"].startswith("M")
        assert "mcs revisions approve" in prop["note"]
        assert g.store.node(fact_id)["content"] == "研发部不属于公司甲"
    finally:
        g.shutdown()


def test_revisions_cli_list_show_approve_undo_and_reject(tmp_path: Path, capsys):
    db = tmp_path / "cli_rev.db"
    fact_id, _ = _seed_wrong_fact(db)
    missing = tmp_path / "nope.db"
    assert cli_main(["revisions", "list", "--db", str(missing)]) == 1
    assert not missing.exists()

    g = Graph(db, llm=None, budget=RequestBudget(strict=False))
    try:
        mgr = HostSessionManager(g, allow_revise=True)
        read = mgr.call_tool("read_source", {"node_id": fact_id, "scope": "quote"})
        prop = mgr.call_tool(
            "revise",
            {
                "task_id": read["task_id"],
                "target": fact_id,
                "operation": "correct",
                "replacement": {"text": "研发部属于公司甲"},
                "evidence": [read["ref"]],
                "reason": "多出否定",
            },
        )
        rev_id = prop["content"]
    finally:
        g.shutdown()

    # list & show are physically read-only.
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    assert cli_main(["revisions", "list", "--db", str(db), "--status", "pending", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [i["id"] for i in listed] == [rev_id]
    assert cli_main(["revisions", "show", rev_id, "--db", str(db), "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["status"] == "pending" and shown["stale"] is False
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before

    # Approve and verify content updated, then undo and verify restored.
    assert cli_main(["revisions", "approve", rev_id, "--db", str(db), "--reason", "核对原文确认"]) == 0
    capsys.readouterr()
    g_check = Graph(db, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        assert g_check.store.node(fact_id)["content"] == "研发部属于公司甲"
    finally:
        g_check.shutdown()

    assert cli_main(["revisions", "undo", rev_id, "--db", str(db)]) == 0
    capsys.readouterr()
    g_check2 = Graph(db, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        assert g_check2.store.node(fact_id)["content"] == "研发部不属于公司甲"
    finally:
        g_check2.shutdown()

    # Create a new proposal and reject it cleanly.
    g_rej = Graph(db, llm=None, budget=RequestBudget(strict=False))
    try:
        mgr = HostSessionManager(g_rej, allow_revise=True)
        read = mgr.call_tool("read_source", {"node_id": fact_id, "scope": "quote"})
        prop2 = mgr.call_tool(
            "revise",
            {
                "task_id": read["task_id"],
                "target": fact_id,
                "operation": "correct",
                "replacement": {"text": "研发部临时隶属公司甲"},
                "evidence": [read["ref"]],
                "reason": "尝试修改",
            },
        )
        rev2 = prop2["content"]
    finally:
        g_rej.shutdown()

    assert cli_main(["revisions", "reject", rev2, "--db", str(db), "--reason", "原文无临时字样"]) == 0
    capsys.readouterr()
    g_check3 = Graph(db, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        assert g_check3.store.node(fact_id)["content"] == "研发部不属于公司甲"
        assert g_check3.revisions.show(rev2)["status"] == "rejected"
    finally:
        g_check3.shutdown()
