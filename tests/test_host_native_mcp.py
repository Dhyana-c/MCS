"""Tests for physical read-only Graph/Store, HostSessionManager, and keyless stdio MCP."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs_agent.host_session import HostSessionManager
from mcs_agent.tools import ToolsetConfig
from mcs_mcp.server import HostNativeMCPServer, build_host_native_fastmcp, main
from tests.graph_helpers import company


def _build_sample_db(path: Path, count: int = 8) -> tuple[str, str]:
    g = Graph(path, budget=RequestBudget(strict=False))
    try:
        doc, data = company(count)
        res = g.ingest(doc, data=data)
        return res["entities"]["C"], res["source"]
    finally:
        g.shutdown()


def test_physical_readonly_rejects_missing_legacy_and_writes(tmp_path: Path):
    missing = tmp_path / "does_not_exist.db"
    with pytest.raises(FileNotFoundError):
        Graph(missing, llm=None, readonly=True)
    assert not missing.exists()

    legacy = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy)
    conn.execute("CREATE TABLE nodes(id TEXT PRIMARY KEY)")
    conn.commit()
    conn.close()
    before = hashlib.sha256(legacy.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="native MCS graph"):
        Graph(legacy, llm=None, readonly=True)
    assert hashlib.sha256(legacy.read_bytes()).hexdigest() == before

    native = tmp_path / "native.db"
    center, _ = _build_sample_db(native, count=3)
    # Remove neighborhood_pages to simulate an older native v1 DB.
    conn = sqlite3.connect(native)
    conn.execute("DROP TABLE IF EXISTS neighborhood_pages")
    conn.commit()
    conn.close()
    snap = hashlib.sha256(native.read_bytes()).hexdigest()

    ro = Graph(native, llm=None, readonly=True)
    try:
        assert ro.readonly is True
        assert not ro.store.has_table("neighborhood_pages")
        with ro.query_scope("company", "company"):
            out = ro.associate(center)
        assert center in out
        with pytest.raises(PermissionError):
            with ro.store.write():
                pass
        with pytest.raises(PermissionError):
            ro.repartition([center])
        with pytest.raises(PermissionError):
            ro.ingest("new data", data={"entities": [], "facts": [], "events": []})
    finally:
        ro.shutdown()
    assert hashlib.sha256(native.read_bytes()).hexdigest() == snap


def test_host_session_task_isolation_and_eviction(tmp_path: Path):
    db = tmp_path / "sample.db"
    center, _ = _build_sample_db(db, count=4)
    g = Graph(db, llm=None, readonly=True, budget=RequestBudget(strict=False))
    now = [100.0]
    try:
        mgr = HostSessionManager(
            g,
            allow_learn=False,
            allow_revise=False,
            max_tasks=2,
            idle_ttl_seconds=60,
            clock=lambda: now[0],
        )
        r1 = mgr.call_tool("search", {"query": "公司"})
        assert r1["status"] == "ok" and r1["ref"] == "R1"
        t1 = r1["task_id"]

        # Omitting task_id must always create a fresh isolated task.
        r2 = mgr.call_tool("search", {"query": "员工0"})
        t2 = r2["task_id"]
        assert t2 != t1

        # Cross-task isolation: t2 has no R2 yet, so referencing t1's R2 must fail.
        t1_r2 = mgr.call_tool("associate", {"task_id": t1, "seed_id": center})
        assert t1_r2["status"] == "ok" and t1_r2["ref"] == "R2"
        cross = mgr.call_tool("restore", {"task_id": t2, "ref": "R2"})
        assert cross["status"] == "error"

        # R1 in t2 resolves only to t2's record, never t1's.
        t2_r1 = mgr.call_tool("restore", {"task_id": t2, "ref": "R1"})
        assert t2_r1["status"] == "ok" and "员工0" in t2_r1["content"]
        assert t2_r1["content"].endswith(r2["content"])

        # Same-task restore succeeds.
        same = mgr.call_tool("restore", {"task_id": t1, "ref": "R1"})
        assert same["status"] == "ok" and "公司" in same["content"]

        # Consecutive associate calls succeed (incoming reset between calls).
        a2 = mgr.call_tool("associate", {"task_id": t1, "seed_id": center})
        assert a2["status"] == "ok"

        # Hidden/removed fields and disabled writes are rejected at execution layer.
        assert mgr.call_tool("search", {"query": "x", "universe": "other"})["status"] == "error"
        assert mgr.call_tool("associate", {"seed_id": center, "limit": 1})["status"] == "error"
        assert mgr.call_tool("learn", {"text": "hack"})["status"] == "error"
        assert mgr.call_tool("revise", {"target": "F1"})["status"] == "error"

        # max_tasks=2 evicts oldest when a third task is created.
        r3 = mgr.call_tool("recall", {})
        t3 = r3["task_id"]
        assert t3 not in (t1, t2)
        assert mgr.active_task_count() == 2

        # TTL eviction clears idle tasks.
        now[0] += 120.0
        assert mgr.active_task_count() == 0
        assert mgr.call_tool("recall", {"task_id": t3})["status"] == "error"
    finally:
        g.shutdown()


def test_host_session_active_grouping_recovers_full_one_hop(tmp_path: Path):
    db = tmp_path / "big.db"
    center, _ = _build_sample_db(db, count=80)
    g = Graph(db, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        full_lines = g.associate(center).splitlines()
        assert len(full_lines) == 82

        mgr = HostSessionManager(g, max_output_bytes=2048)
        first = mgr.call_tool("associate", {"seed_id": center})
        assert first["status"] == "ok"
        assert first["navigation"]["groups"] >= 2
        assert len(json.dumps(first, ensure_ascii=False).encode("utf-8")) <= 2048

        tid = first["task_id"]
        seen_lines = set(first["content"].splitlines())
        nxt = first["navigation"]["next_restore"]
        while nxt is not None:
            page = mgr.call_tool("restore", {"task_id": tid, "ref": nxt["ref"], "group": nxt["group"]})
            assert page["status"] == "ok"
            assert len(json.dumps(page, ensure_ascii=False).encode("utf-8")) <= 2048
            seen_lines.update(page["content"].splitlines())
            nxt = page["navigation"]["next_restore"]
        assert seen_lines == set(full_lines)
    finally:
        g.shutdown()


def test_main_host_native_cli_validation(tmp_path: Path):
    assert main(["--host-native"]) == 2
    assert main(["--host-native", "--db", str(tmp_path / "a.db"), "--config", "x.yaml"]) == 2
    assert main(["--host-native", "--db", str(tmp_path / "missing.db")]) == 1
    assert not (tmp_path / "missing.db").exists()
    with pytest.raises(SystemExit) as exc:
        main(["--host-native", "--db", str(tmp_path / "a.db"), "--tools", "huge"])
    assert exc.value.code == 2


def test_host_tool_tiers_default_to_core(tmp_path: Path):
    db = tmp_path / "tier.db"
    _build_sample_db(db, count=2)

    core = HostNativeMCPServer(str(db))
    try:
        assert set(core.tool_specs) == {"search", "read_source", "restore"}
        hidden = core.call_tool("associate", {"seed_id": "E1"})
        assert hidden["status"] == "error" and "not exposed" in hidden["error"]
        unknown = core.call_tool("nosuch", {})
        assert unknown["status"] == "error" and unknown["error"].endswith("unknown tool: nosuch")
    finally:
        core.shutdown()

    # Write tools follow their own flags and are not hidden by the core tier.
    writer = HostNativeMCPServer(str(db), tools="core", allow_learn=True, allow_revise=True)
    try:
        assert set(writer.tool_specs) == {"search", "read_source", "restore", "learn", "revise"}
    finally:
        writer.shutdown()

    full = HostNativeMCPServer(str(db), tools="full")
    try:
        assert set(full.tool_specs) == {
            "search",
            "associate",
            "reason",
            "timeline",
            "recall",
            "read_source",
            "events_for",
            "restore",
        }
    finally:
        full.shutdown()

    with pytest.raises(ValueError, match="tool tier"):
        HostNativeMCPServer(str(db), tools="huge")


def test_host_session_toolset_filter_fails_fast_on_unknown_names(tmp_path: Path):
    db = tmp_path / "names.db"
    _build_sample_db(db, count=1)
    g = Graph(db, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        with pytest.raises(ValueError, match="unknown host tool"):
            HostSessionManager(g, tools=ToolsetConfig(enabled=["search", "serach"]))

        # No filter keeps every tool for existing callers; restore always accompanies reads.
        assert "associate" in HostSessionManager(g).tool_specs
        assert set(HostSessionManager(g, tools=ToolsetConfig(enabled=["search"])).tool_specs) == {
            "search",
            "restore",
        }
    finally:
        g.shutdown()


def test_search_reports_found_none_and_empty_graph(tmp_path: Path):
    empty = tmp_path / "empty.db"
    Graph(empty, llm=None, budget=RequestBudget(strict=False)).shutdown()
    g = Graph(empty, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        miss = HostSessionManager(g).call_tool("search", {"query": "anything"})
        assert miss["status"] == "ok"
        assert miss["state"] == "empty_graph" and "no documents" in miss["note"]
    finally:
        g.shutdown()

    db = tmp_path / "seeded.db"
    _build_sample_db(db, count=3)
    g = Graph(db, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        mgr = HostSessionManager(g)
        hit = mgr.call_tool("search", {"query": "公司"})
        assert hit["status"] == "ok" and hit["state"] == "found" and "note" not in hit
        miss = mgr.call_tool("search", {"query": "zzqxv-nothing-matches"})
        assert miss["status"] == "ok"
        assert miss["state"] == "none" and "No records matched" in miss["note"]
    finally:
        g.shutdown()


async def test_fastmcp_preserves_exact_shared_schema(tmp_path: Path):
    db = tmp_path / "schema.db"
    center, _ = _build_sample_db(db, count=2)
    server = HostNativeMCPServer(str(db), tools="full")
    try:
        mcp_server = build_host_native_fastmcp(server)
        tools = {t.name: t for t in await mcp_server.list_tools()}
        assert set(tools) == {
            "search",
            "associate",
            "reason",
            "timeline",
            "recall",
            "read_source",
            "events_for",
            "restore",
        }
        assert "universe" not in tools["search"].inputSchema["properties"]
        assert "limit" not in tools["associate"].inputSchema["properties"]
        assert "task_id" in tools["search"].inputSchema["properties"]

        blocks = await mcp_server.call_tool("associate", {"seed_id": center, "limit": 1})
        text = blocks[0][0].text if isinstance(blocks, tuple) else blocks[0].text
        assert json.loads(text)["status"] == "error"
    finally:
        server.shutdown()


async def test_real_stdio_roundtrip_without_keys(tmp_path: Path):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    db = tmp_path / "stdio.db"
    _, source_id = _build_sample_db(db, count=3)
    env = {
        k: v
        for k, v in os.environ.items()
        if not any(tok in k.upper() for tok in ("API_KEY", "AUTH_TOKEN", "MCS_"))
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            "import sys; from mcs_mcp.server import main; raise SystemExit(main(sys.argv[1:]))",
            "--host-native",
            "--db",
            str(db),
        ],
        env=env,
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = {t.name for t in listed.tools}
            # Default tier: core read tools only, no write tools without flags.
            assert names == {"search", "read_source", "restore"}

            res1 = await session.call_tool("search", {"query": "公司"})
            p1 = json.loads(res1.content[0].text)
            assert p1["status"] == "ok" and p1["task_id"] and p1["state"] == "found"

            res2 = await session.call_tool(
                "read_source",
                {"task_id": p1["task_id"], "node_id": source_id, "scope": "chunk"},
            )
            p2 = json.loads(res2.content[0].text)
            assert p2["status"] == "ok" and "公司甲" in p2["content"]

            res3 = await session.call_tool(
                "restore", {"task_id": p1["task_id"], "ref": p2["ref"], "offset": 0}
            )
            p3 = json.loads(res3.content[0].text)
            assert p3["status"] == "ok" and "公司甲" in p3["content"]

            # A search without task_id opens a fresh task; p2's ref stays foreign to it.
            res4 = await session.call_tool("search", {"query": "员工"})
            p4 = json.loads(res4.content[0].text)
            assert p4["status"] == "ok" and p4["task_id"] != p1["task_id"]
            res5 = await session.call_tool(
                "restore", {"task_id": p4["task_id"], "ref": p2["ref"], "offset": 0}
            )
            assert json.loads(res5.content[0].text)["status"] == "error"
    _ = time.monotonic()
