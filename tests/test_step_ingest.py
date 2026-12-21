"""Tests for the four-stage pausable incremental ingest pipeline."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from mcs.core.graph import Graph
from mcs.core.ingest import validate
from mcs.core.request_budget import RequestBudget
from mcs.core.step_ingest import IngestSessionManager
from mcs_agent.host_session import HostSessionManager


def _drive(mgr: IngestSessionManager, task_id: str, text: str, extract_data: dict, pick=None):
    step = mgr.handle(task_id, {"text": text})
    while step["status"] in ("pending", "stale"):
        if step["action"] == "extract":
            reply = extract_data
        else:
            reply = pick(step) if pick else {"matches": {}}
        step = mgr.handle(task_id, {"step_id": step["step_id"], "response": reply})
    return step


def test_validate_rejects_bad_aliases_description_and_anchor():
    body = "张三在星海科技工作。"
    with pytest.raises(ValueError, match="aliases"):
        validate(
            body,
            {
                "entities": [{"id": "a", "name": "张三", "quote": "张三", "aliases": [123]}],
                "facts": [],
                "events": [],
            },
        )
    with pytest.raises(ValueError, match="description"):
        validate(
            body,
            {
                "entities": [{"id": "a", "name": "张三", "quote": "张三", "description": 99}],
                "facts": [],
                "events": [],
            },
        )
    with pytest.raises(ValueError, match="anchor"):
        validate(
            body,
            {
                "entities": [{"id": "a", "name": "张三", "quote": "张三"}],
                "facts": [],
                "events": [
                    {
                        "text": "张三工作",
                        "refs": ["a"],
                        "quote": "张三",
                        "time": "张三",
                        "anchor": 42,
                    }
                ],
            },
        )


def test_step_ingest_matches_standalone_and_supports_replay(tmp_path: Path):
    text = "张三于2022年加入星海科技，正式编制属于研发部。"
    data = {
        "entities": [
            {"id": "a", "name": "张三", "quote": "张三"},
            {"id": "b", "name": "星海科技", "quote": "星海科技"},
            {"id": "c", "name": "研发部", "quote": "研发部"},
        ],
        "facts": [
            {"text": "张三正式编制属于研发部", "refs": ["a", "c"], "quote": "正式编制属于研发部"},
        ],
        "events": [
            {
                "text": "张三于2022年加入星海科技",
                "refs": ["a", "b"],
                "quote": "张三于2022年加入星海科技",
                "time": "2022年",
                "date": "2022",
            }
        ],
    }

    g1 = Graph(tmp_path / "standalone.db", budget=RequestBudget(strict=False))
    g2 = Graph(tmp_path / "host.db", llm=None, budget=RequestBudget(strict=False))
    try:
        g1.writer.ask = lambda *args: data
        g1.ingest_document(text, None)

        mgr = IngestSessionManager(g2)
        s0 = mgr.handle("t1", {"text": text})
        assert s0["status"] == "pending" and s0["action"] == "extract"
        # Nothing persisted before extract commits.
        assert g2.store.rows("SELECT id FROM originals") == []
        assert g2.store.rows("SELECT id FROM documents") == []

        done = mgr.handle("t1", {"step_id": s0["step_id"], "response": data})
        assert done["status"] == "committed" and done["committed_chunks"] == 1
        # Replay of committed step_id returns cached summary without double-writing.
        replay = mgr.handle("t1", {"step_id": s0["step_id"], "response": data})
        assert replay == done

        for sql in (
            "SELECT count(*) FROM nodes WHERE kind='entity'",
            "SELECT count(*) FROM nodes WHERE kind='fact'",
            "SELECT count(*) FROM events",
            "SELECT count(*) FROM evidence",
            "SELECT count(*) FROM pending",
        ):
            assert g1.store.rows(sql)[0][0] == g2.store.rows(sql)[0][0], sql

        # Re-submitting identical text is immediately duplicate without asking for extract.
        dup = mgr.handle("t2", {"text": text})
        assert dup["status"] == "duplicate"
    finally:
        g1.shutdown()
        g2.shutdown()


def test_step_ingest_detects_concurrent_empty_candidate_phantom_and_forged_ids(tmp_path: Path):
    g = Graph(tmp_path / "race.db", llm=None, budget=RequestBudget(strict=False))
    try:
        # Seed shared company so both tasks pause at resolve_entities while 张三 has 0 candidates.
        seed_text = "星海科技是一家公司。"
        seed_data = {
            "entities": [{"id": "co", "name": "星海科技", "quote": "星海科技"}],
            "facts": [],
            "events": [],
        }
        mgr = IngestSessionManager(g)
        assert _drive(mgr, "seed", seed_text, seed_data)["status"] == "committed"
        co_id = g.store.rows("SELECT id FROM nodes WHERE name='星海科技'")[0][0]

        text_a = "张三在星海科技工作。"
        data_a = {
            "entities": [
                {"id": "p", "name": "张三", "quote": "张三"},
                {"id": "co", "name": "星海科技", "quote": "星海科技"},
            ],
            "facts": [{"text": "张三在星海科技工作", "refs": ["p", "co"], "quote": "张三在星海科技工作"}],
            "events": [],
        }
        text_b = "张三负责星海科技研发。"
        data_b = {
            "entities": [
                {"id": "p", "name": "张三", "quote": "张三"},
                {"id": "co", "name": "星海科技", "quote": "星海科技"},
            ],
            "facts": [{"text": "张三负责星海科技研发", "refs": ["p", "co"], "quote": "张三负责星海科技研发"}],
            "events": [],
        }

        sa0 = mgr.handle("taskA", {"text": text_a})
        sb0 = mgr.handle("taskB", {"text": text_b})
        sa1 = mgr.handle("taskA", {"step_id": sa0["step_id"], "response": data_a})
        sb1 = mgr.handle("taskB", {"step_id": sb0["step_id"], "response": data_b})
        assert sa1["action"] == "resolve_entities" and sb1["action"] == "resolve_entities"
        # Neither task sees 张三 yet.
        assert {item["id"] for item in sa1["material"]} == {"co"}
        assert {item["id"] for item in sb1["material"]} == {"co"}

        # Cross-task step_id rejected.
        assert mgr.handle("taskB", {"step_id": sa1["step_id"], "response": {"matches": {}}})["status"] == "stale"

        # Forged raw DB ID rejected.
        forged = mgr.handle("taskA", {"step_id": sa1["step_id"], "response": {"matches": {"co": co_id}}})
        assert forged["status"] == "rejected"

        # Task A commits first, creating 张三.
        done_a = mgr.handle("taskA", {"step_id": sa1["step_id"], "response": {"matches": {"co": "k0"}}})
        assert done_a["status"] == "committed"
        assert len(g.store.rows("SELECT id FROM nodes WHERE name='张三'")) == 1

        # Task B submits stale decision; phantom re-check must catch new 张三 and return stale!
        stale_b = mgr.handle("taskB", {"step_id": sb1["step_id"], "response": {"matches": {"co": "k0"}}})
        assert stale_b["status"] == "stale" and stale_b["action"] == "resolve_entities"
        assert {item["id"] for item in stale_b["material"]} == {"p", "co"}

        # Task B picks both k0 matches -> enters resolve_facts because (张三, 星海科技) now shares participants with Task A's fact!
        fact_step = mgr.handle(
            "taskB",
            {"step_id": stale_b["step_id"], "response": {"matches": {"p": "k0", "co": "k0"}}},
        )
        assert fact_step["status"] == "pending" and fact_step["action"] == "resolve_facts"
        done_b = mgr.handle("taskB", {"step_id": fact_step["step_id"], "response": {"matches": {}}})
        assert done_b["status"] == "committed"
        assert len(g.store.rows("SELECT id FROM nodes WHERE name='张三'")) == 1
        assert len(g.store.rows("SELECT id FROM nodes WHERE name='星海科技'")) == 1
        assert len(g.store.rows("SELECT id FROM nodes WHERE kind='fact'")) == 2
    finally:
        g.shutdown()


def test_step_ingest_four_stage_fact_dedup_and_multichunk_resume(tmp_path: Path):
    g = Graph(tmp_path / "multi.db", llm=None, budget=RequestBudget(strict=False))
    try:
        mgr = IngestSessionManager(g, chunk_chars=20)
        text = "甲公司聘用了乙作为工程师。丙部门隶属于甲公司。"
        # First chunk commits; second chunk waits; simulate restart with fresh manager.
        s0 = mgr.handle("t1", {"text": text})
        assert s0["total_chunks"] >= 2 and s0["chunk_index"] == 0
        c0 = s0["material"]
        s1 = mgr.handle(
            "t1",
            {
                "step_id": s0["step_id"],
                "response": {
                    "entities": [
                        {"id": "a", "name": "甲公司", "quote": "甲公司"},
                        {"id": "b", "name": "乙", "quote": "乙"},
                    ],
                    "facts": [{"text": "甲公司聘用了乙", "refs": ["a", "b"], "quote": c0}],
                    "events": [],
                },
            },
        )
        assert s1["status"] == "pending" and s1["action"] == "extract" and s1["chunk_index"] == 1

        # Fresh manager simulates process restart; must skip chunk 0 and start at chunk 1.
        mgr2 = IngestSessionManager(g, chunk_chars=20)
        r0 = mgr2.handle("t2", {"text": text})
        assert r0["status"] == "pending" and r0["chunk_index"] == 1
        c1 = r0["material"]
        r1 = mgr2.handle(
            "t2",
            {
                "step_id": r0["step_id"],
                "response": {
                    "entities": [
                        {"id": "a", "name": "甲公司", "quote": "甲公司"},
                        {"id": "c", "name": "丙部门", "quote": "丙部门"},
                    ],
                    "facts": [{"text": "丙部门隶属甲公司", "refs": ["c", "a"], "quote": c1}],
                    "events": [],
                },
            },
        )
        assert r1["action"] == "resolve_entities"
        r2 = mgr2.handle("t2", {"step_id": r1["step_id"], "response": {"matches": {"a": "k0"}}})
        assert r2["status"] == "committed" and r2["committed_chunks"] == r2["total_chunks"]

        # Verify cache clearing on HostSessionManager after learn commit.
        hs = HostSessionManager(g, allow_learn=True, learn_driver=mgr2.handle)
        q1 = hs.call_tool("read_source", {"node_id": r2["sources"][0], "scope": "chunk"})
        assert q1["status"] == "ok"
        tid = q1["task_id"]
        assert hs._tasks[tid].state.cache
        hs.call_tool("learn", {"task_id": tid, "text": text})
        assert hs._tasks[tid].state.cache == {}

        # Verify resolve_facts stage triggers on same participants with paraphrase.
        text_p = "甲公司雇佣乙担任研发。"
        d_p = {
            "entities": [
                {"id": "a", "name": "甲公司", "quote": "甲公司"},
                {"id": "b", "name": "乙", "quote": "乙"},
            ],
            "facts": [{"text": "甲公司雇佣乙", "refs": ["a", "b"], "quote": text_p}],
            "events": [],
        }
        p0 = mgr2.handle("t3", {"text": text_p})
        p1 = mgr2.handle("t3", {"step_id": p0["step_id"], "response": d_p})
        assert p1["action"] == "resolve_entities"
        p2 = mgr2.handle(
            "t3",
            {"step_id": p1["step_id"], "response": {"matches": {"a": "k0", "b": "k0"}}},
        )
        assert p2["action"] == "resolve_facts"
        p3 = mgr2.handle("t3", {"step_id": p2["step_id"], "response": {"matches": {"0": "k0"}}})
        assert p3["status"] == "committed"
        assert len(g.store.rows("SELECT id FROM nodes WHERE kind='fact'")) == 2
    finally:
        g.shutdown()


async def test_stdio_allow_learn_offline_write_and_read(tmp_path: Path):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    db = tmp_path / "learn_stdio.db"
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
            "--allow-learn",
            "--db",
            str(db),
        ],
        env=env,
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            s0 = json.loads(
                (await session.call_tool("learn", {"text": "张三在星海科技工作。"})).content[0].text
            )
            assert s0["status"] == "pending" and s0["action"] == "extract"
            done = json.loads(
                (
                    await session.call_tool(
                        "learn",
                        {
                            "task_id": s0["task_id"],
                            "step_id": s0["step_id"],
                            "response": {
                                "entities": [
                                    {"id": "a", "name": "张三", "quote": "张三"},
                                    {"id": "b", "name": "星海科技", "quote": "星海科技"},
                                ],
                                "facts": [
                                    {
                                        "text": "张三在星海科技工作",
                                        "refs": ["a", "b"],
                                        "quote": "张三在星海科技工作",
                                    }
                                ],
                                "events": [],
                            },
                        },
                    )
                ).content[0].text
            )
            assert done["status"] == "committed"

            found = json.loads(
                (await session.call_tool("search", {"query": "张三"})).content[0].text
            )
            assert found["status"] == "ok" and "星海科技" in found["content"]
