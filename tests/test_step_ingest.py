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
            "facts": [
                {"text": "张三在星海科技工作", "refs": ["p", "co"], "quote": "张三在星海科技工作"}
            ],
            "events": [],
        }
        text_b = "张三负责星海科技研发。"
        data_b = {
            "entities": [
                {"id": "p", "name": "张三", "quote": "张三"},
                {"id": "co", "name": "星海科技", "quote": "星海科技"},
            ],
            "facts": [
                {
                    "text": "张三负责星海科技研发",
                    "refs": ["p", "co"],
                    "quote": "张三负责星海科技研发",
                }
            ],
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
        assert (
            mgr.handle("taskB", {"step_id": sa1["step_id"], "response": {"matches": {}}})["status"]
            == "stale"
        )

        # Forged raw DB ID rejected.
        forged = mgr.handle(
            "taskA", {"step_id": sa1["step_id"], "response": {"matches": {"co": co_id}}}
        )
        assert forged["status"] == "rejected"

        # Task A commits first, creating 张三.
        done_a = mgr.handle(
            "taskA", {"step_id": sa1["step_id"], "response": {"matches": {"co": "k0"}}}
        )
        assert done_a["status"] == "committed"
        assert len(g.store.rows("SELECT id FROM nodes WHERE name='张三'")) == 1

        # Task B submits stale decision; phantom re-check must catch new 张三 and return stale!
        stale_b = mgr.handle(
            "taskB", {"step_id": sb1["step_id"], "response": {"matches": {"co": "k0"}}}
        )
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
                )
                .content[0]
                .text
            )
            assert done["status"] == "committed"

            found = json.loads(
                (await session.call_tool("search", {"query": "张三"})).content[0].text
            )
            assert found["status"] == "ok" and "星海科技" in found["content"]


def test_step_ingest_handles_more_than_eight_shared_facts_without_stale_loop(tmp_path: Path):
    g = Graph(tmp_path / "many_facts.db", llm=None, budget=RequestBudget(strict=False))
    try:
        mgr = IngestSessionManager(g)
        for i in range(9):
            text = f"张三在星海科技完成第{i}项工作。"
            data = {
                "entities": [
                    {"id": "a", "name": "张三", "quote": "张三"},
                    {"id": "b", "name": "星海科技", "quote": "星海科技"},
                ],
                "facts": [
                    {"text": f"张三在星海科技完成第{i}项工作", "refs": ["a", "b"], "quote": text}
                ],
                "events": [],
            }
            done = _drive(
                mgr,
                f"t{i}",
                text,
                data,
                pick=lambda step: (
                    {"matches": {"a": "k0", "b": "k0"}}
                    if step["action"] == "resolve_entities"
                    else {"matches": {}}
                ),
            )
            assert done["status"] == "committed", f"failed on fact {i}: {done}"
        assert len(g.store.rows("SELECT id FROM nodes WHERE kind='fact'")) == 9

        # 10th fact must see all 9 candidates across bounded steps without false stale loop.
        text10 = "张三在星海科技完成第9项工作。"
        data10 = {
            "entities": [
                {"id": "a", "name": "张三", "quote": "张三"},
                {"id": "b", "name": "星海科技", "quote": "星海科技"},
            ],
            "facts": [{"text": "张三在星海科技完成第9项工作", "refs": ["a", "b"], "quote": text10}],
            "events": [],
        }
        s0 = mgr.handle("t9", {"text": text10})
        s1 = mgr.handle("t9", {"step_id": s0["step_id"], "response": data10})
        assert s1["action"] == "resolve_entities"
        s2 = mgr.handle(
            "t9", {"step_id": s1["step_id"], "response": {"matches": {"a": "k0", "b": "k0"}}}
        )
        assert s2["status"] == "pending" and s2["action"] == "resolve_facts"
        assert len(s2["material"][0]["candidates"]) == 8
        s3 = mgr.handle("t9", {"step_id": s2["step_id"], "response": {"matches": {}}})
        assert s3["status"] == "pending" and s3["action"] == "resolve_facts"
        assert len(s3["material"][0]["candidates"]) == 1
        candidate_texts = set(s2["material"][0]["candidates"].values()) | set(
            s3["material"][0]["candidates"].values()
        )
        assert len(candidate_texts) == 9
        done10 = mgr.handle("t9", {"step_id": s3["step_id"], "response": {"matches": {}}})
        assert done10["status"] == "committed"
        assert len(g.store.rows("SELECT id FROM nodes WHERE kind='fact'")) == 10
    finally:
        g.shutdown()


def test_step_ingest_freezes_entity_snapshot_against_concurrent_modification(tmp_path: Path):
    g = Graph(tmp_path / "entity_mut.db", llm=None, budget=RequestBudget(strict=False))
    try:
        mgr = IngestSessionManager(g)
        seed_text = "张三在星海科技任职。"
        seed_data = {
            "entities": [
                {"id": "a", "name": "张三", "quote": "张三"},
                {"id": "b", "name": "星海科技", "quote": "星海科技"},
            ],
            "facts": [{"text": "张三在星海科技任职", "refs": ["a", "b"], "quote": seed_text}],
            "events": [],
        }
        assert _drive(mgr, "seed", seed_text, seed_data)["status"] == "committed"
        co_id = g.store.rows("SELECT id FROM nodes WHERE name='星海科技'")[0][0]

        text2 = "张三主导星海科技架构。"
        data2 = {
            "entities": [
                {"id": "a", "name": "张三", "quote": "张三"},
                {"id": "b", "name": "星海科技", "quote": "星海科技"},
            ],
            "facts": [{"text": "张三主导星海科技架构", "refs": ["a", "b"], "quote": text2}],
            "events": [],
        }
        s0 = mgr.handle("t1", {"text": text2})
        s1 = mgr.handle("t1", {"step_id": s0["step_id"], "response": data2})
        assert s1["action"] == "resolve_entities"

        # Mutate candidate entity content while host is deciding resolve_entities.
        with g.store.write() as db:
            db.execute("UPDATE nodes SET content='已变更的另一家公司' WHERE id=?", (co_id,))

        # Must detect stale_entities immediately rather than overwriting the entity snapshot!
        stale = mgr.handle(
            "t1", {"step_id": s1["step_id"], "response": {"matches": {"a": "k0", "b": "k0"}}}
        )
        assert stale["status"] == "stale" and stale["action"] == "resolve_entities"
    finally:
        g.shutdown()


def test_step_ingest_respects_max_output_bytes_and_learn_schema(tmp_path: Path):
    db = tmp_path / "nested" / "sub" / "cap.db"
    g = Graph(db, llm=None, budget=RequestBudget(strict=False))
    try:
        # Tight 2,048-byte limit must reject oversized extract cleanly within cap.
        small_mgr = IngestSessionManager(g, max_output_bytes=2048)
        hs_small = HostSessionManager(
            g, allow_learn=True, max_output_bytes=2048, learn_driver=small_mgr.handle
        )
        assert hs_small.tool_specs["learn"]["function"]["parameters"]["required"] == []
        long_text = "张三在星海科技工作。" * 200
        out = hs_small.call_tool("learn", {"text": long_text})
        assert out["status"] in ("error", "rejected")
        assert len(json.dumps(out, ensure_ascii=False).encode("utf-8")) <= 2048

        # Continuation call without `text` is accepted at schema level (not rejected for missing text).
        missing_both = hs_small.call_tool("learn", {})
        assert missing_both["status"] in ("error", "rejected")

        # 8,192-byte limit auto-chunks long text so extract response fits strictly <= 8192 bytes.
        med_mgr = IngestSessionManager(g, max_output_bytes=8192)
        hs_med = HostSessionManager(
            g, allow_learn=True, max_output_bytes=8192, learn_driver=med_mgr.handle
        )
        out2 = hs_med.call_tool("learn", {"text": long_text})
        assert out2["status"] == "pending" and out2["action"] == "extract"
        assert len(json.dumps(out2, ensure_ascii=False).encode("utf-8")) <= 8192
    finally:
        g.shutdown()


def test_resolution_rounds_consider_all_candidates_and_compare_nominees():
    from mcs.core.resolution import candidate_rounds

    candidates = {f"E{i}": [str(i)] for i in range(19)}
    plan = candidate_rounds([{"id": "a", "item": "person", "candidates": candidates}])
    first = next(plan)
    second = plan.send({"a": "E2"})
    third = plan.send({"a": "E12"})
    assert set(first[0]["candidates"]) | set(second[0]["candidates"]) | set(
        third[0]["candidates"]
    ) == set(candidates)
    final = plan.send({"a": "E18"})
    assert set(final[0]["candidates"]) == {"E2", "E12", "E18"}
    with pytest.raises(StopIteration) as done:
        plan.send({"a": "E18"})
    assert done.value.value == {"a": "E18"}


def test_resolution_rounds_reject_indivisible_candidate_or_finalists():
    from mcs.core.request_budget import TooLarge
    from mcs.core.resolution import candidate_rounds

    group = {"id": "a", "item": "person", "candidates": {"E0": "a", "E1": "b"}}
    impossible = candidate_rounds([group], fits=lambda batch: False)
    with pytest.raises(TooLarge, match="complete resolution candidate"):
        next(impossible)
    single = candidate_rounds(
        [group], fits=lambda batch: sum(len(g["candidates"]) for g in batch) <= 1
    )
    assert list(next(single)[0]["candidates"]) == ["E0"]
    assert list(single.send({"a": "E0"})[0]["candidates"]) == ["E1"]
    with pytest.raises(TooLarge, match="Final resolution candidates"):
        single.send({"a": "E1"})


def test_native_and_host_resolution_can_select_candidate_past_first_page(tmp_path):
    from tests.graph_helpers import provider

    graph = Graph(tmp_path / "all_candidates.db", budget=RequestBudget(strict=False))
    try:
        ids = []
        for i in range(12):
            body = f"Alex works in department {i}"
            data = {
                "entities": [
                    {"id": "a", "name": "Alex", "quote": body, "description": f"department {i}"}
                ],
                "facts": [],
                "events": [],
            }
            ids.append(graph.ingest(body, data=data, bindings={})["entities"]["a"])
        groups = graph.writer.entity_groups(
            {"entities": [{"id": "a", "name": "Alex", "quote": "Alex visits department 10"}]},
            "__reality__",
        )
        assert len(groups[0]["candidates"]) == 12
        wanted = next(
            key for key, detail in groups[0]["candidates"].items() if detail[1] == "department 10"
        )
        assert wanted == ids[10]
        seen = set()

        def respond(payload):
            request = json.loads(payload["messages"][-1]["content"])
            matches = {}
            for group in request:
                for token, candidate in group["candidates"].items():
                    seen.add(candidate[1])
                    if candidate[1] == "department 10":
                        matches[group["id"]] = token
            return {"content": json.dumps({"matches": matches})}

        graph.writer.llm = provider(respond)
        assert graph.writer.choose(groups) == {"a": wanted}
        assert len(seen) == 12

        mgr = IngestSessionManager(graph, max_output_bytes=8192)
        text = "Alex visits department 10"
        data = {"entities": [{"id": "a", "name": "Alex", "quote": text}], "facts": [], "events": []}
        host_seen = set()

        def pick(step):
            matches = {}
            for group in step["material"]:
                for token, candidate in group["candidates"].items():
                    host_seen.add(candidate[1])
                    if candidate[1] == "department 10":
                        matches[group["id"]] = token
            assert len(json.dumps(step, ensure_ascii=False).encode()) <= 8192
            return {"matches": matches}

        done = _drive(mgr, "host", text, data, pick=pick)
        assert done["status"] == "committed" and done["entities"] == [wanted]
        assert host_seen == seen
    finally:
        graph.shutdown()


def test_entity_vector_threshold_keeps_all_qualifying_candidates(tmp_path):
    np = pytest.importorskip("numpy")

    class Encoder:
        dim = 2
        fingerprint = "all-qualifying"

        def encode(self, texts):
            return np.array([[1, 0] for _ in texts], dtype="<f4")

    graph = Graph(tmp_path / "dense.db", embedding=Encoder())
    try:
        names = [f"Entity{i}" for i in range(12)]
        body = " ".join(names)
        data = {
            "entities": [
                {"id": str(i), "name": name, "quote": name} for i, name in enumerate(names)
            ],
            "facts": [],
            "events": [],
        }
        graph.ingest(body, data=data, bindings={})
        graph.index.refresh(100)
        groups = graph.writer.entity_groups(
            {"entities": [{"id": "new", "name": "Unknown", "quote": "Unknown"}]}, "__reality__"
        )
        assert len(groups[0]["candidates"]) == 12
    finally:
        graph.shutdown()


def test_ingest_alias_guards_block_substrings_pronouns_and_conflicts(tmp_path: Path):
    graph = Graph(tmp_path / "aliases.db", llm=None, budget=RequestBudget(strict=False))
    try:
        # 1. Seed Rosalind and Beverly; same-chunk duplicate 'Bev' must not attach to either,
        # 'Ros' (substring of Rosalind) and 'they' (pronoun) must be dropped.
        r1 = graph.ingest(
            "Rosalind: Thanks, Beverly! They are great.",
            doc="s1",
            data={
                "entities": [
                    {
                        "id": "c",
                        "name": "Rosalind",
                        "quote": "Rosalind",
                        "aliases": ["Ros", "They", "Bev"],
                    },
                    {"id": "m", "name": "Beverly", "quote": "Beverly", "aliases": ["Bev"]},
                ],
                "facts": [],
                "events": [],
            },
            bindings={},
        )
        car, mel = r1["entities"]["c"], r1["entities"]["m"]
        assert sorted(
            r[0] for r in graph.store.rows("SELECT name FROM aliases WHERE entity=?", car)
        ) == ["rosalind"]
        assert sorted(
            r[0] for r in graph.store.rows("SELECT name FROM aliases WHERE entity=?", mel)
        ) == ["beverly"]

        # 2. Register legitimate nickname 'Bev' on Beverly cleanly.
        graph.ingest(
            "Rosalind greeted Beverly, known as Bev, again.",
            doc="s2",
            data={
                "entities": [{"id": "m", "name": "Beverly", "quote": "Bev", "aliases": ["Bev"]}],
                "facts": [],
                "events": [],
            },
            bindings={"m": mel},
        )
        assert sorted(
            r[0] for r in graph.store.rows("SELECT name FROM aliases WHERE entity=?", mel)
        ) == ["bev", "beverly"]

        # 3. Cross-chunk conflict: merging into Rosalind with differing name='Bev' or alias='Bev'
        # must NOT copy 'Bev' onto Rosalind.
        graph.ingest(
            "Bev visited Rosalind.",
            doc="s3",
            data={
                "entities": [{"id": "c", "name": "Bev", "quote": "Bev", "aliases": ["Bev"]}],
                "facts": [],
                "events": [],
            },
            bindings={"c": car},
        )
        assert sorted(
            r[0] for r in graph.store.rows("SELECT name FROM aliases WHERE entity=?", car)
        ) == ["rosalind"]

        # 4. Non-conflicting abbreviation merge into Rosalind still registers cleanly.
        graph.ingest(
            "Rosa arrived.",
            doc="s4",
            data={
                "entities": [{"id": "c", "name": "Rosa", "quote": "Rosa", "aliases": []}],
                "facts": [],
                "events": [],
            },
            bindings={"c": car},
        )
        assert sorted(
            r[0] for r in graph.store.rows("SELECT name FROM aliases WHERE entity=?", car)
        ) == ["rosa", "rosalind"]

        # 5. Distinct new entities sharing the same canonical name both keep it for disambiguation.
        r5 = graph.ingest(
            "Another Rosalind joined.",
            doc="s5",
            data={
                "entities": [{"id": "c2", "name": "Rosalind", "quote": "Rosalind"}],
                "facts": [],
                "events": [],
            },
            bindings={},
        )
        c2 = r5["entities"]["c2"]
        assert c2 != car
        assert sorted(
            r[0] for r in graph.store.rows("SELECT name FROM aliases WHERE entity=?", c2)
        ) == ["rosalind"]
    finally:
        graph.shutdown()


def test_p0_p1_p2_host_and_step_ingest_regressions(tmp_path: Path):
    from mcs_agent.graph_tools import build_native_tools, validate_tool_args
    from mcs_agent.host_session import HostSessionManager

    # 1. validate_tool_args rejects explicit JSON null for optional args.
    _, schemas, _ = build_native_tools()
    search_schema = next(s for s in schemas if s["function"]["name"] == "search")
    assert "null" in (validate_tool_args("search", search_schema, {"query": "a", "limit": None}) or "")

    graph = Graph(tmp_path / "reg.db", llm=None, budget=RequestBudget(strict=False))
    try:
        forwarded = []
        mgr = HostSessionManager(
            graph,
            allow_learn=True,
            allow_revise=True,
            learn_driver=lambda tid, payload: (forwarded.append(payload) or {"status": "pending", "step_id": "s1"}),
        )
        # 2. P0-2: learn continuation strictly rejects universe/work_id and text+step_id.
        res_evil = mgr.call_tool(
            "learn", {"step_id": "s1", "response": {}, "universe": "evil", "work_id": "evil"}
        )
        assert res_evil["status"] == "error" and not forwarded
        res_mix = mgr.call_tool("learn", {"text": "hi", "step_id": "s1", "response": {}})
        assert res_mix["status"] == "error" and not forwarded
        for bad in (
            {},
            {"task_id": None, "text": "hi"},
            {"task_id": "", "text": "hi"},
            {"step_id": "s1"},
            {"response": {}},
            {"step_id": "", "response": {}},
            {"text": "   "},
        ):
            assert mgr.call_tool("learn", bad)["status"] == "error" and not forwarded

        # 3. P2: whitespace-only search does not lock empty keywords; valid query sets keywords.
        mgr.call_tool("search", {"query": "   "})
        r_search = mgr.call_tool("search", {"query": "Alice robotics project"})
        entry = mgr._tasks[r_search["task_id"]]
        assert "alice" in entry.state.attention.keywords

        # 4. P1-4: re-proposing a rejected revision returns status='rejected', not 'pending'.
        ing = graph.ingest(
            "Alice works at Acme.",
            doc="d1",
            data={
                "entities": [
                    {"id": "a", "name": "Alice", "quote": "Alice"},
                    {"id": "b", "name": "Acme", "quote": "Acme"},
                ],
                "facts": [{"text": "Alice works at Acme", "refs": ["a", "b"], "quote": "Alice works at Acme."}],
                "events": [],
            },
        )
        fact_id = ing["facts"][0]
        mid = graph.revisions.propose(
            fact_id, "correct", {"text": "Alice leads Acme"}, [ing["source"]], "test"
        )
        graph.revisions.decide(mid, approved=False, reason="nope", reviewer="human")
        r_read = mgr.call_tool("read_source", {"node_id": fact_id})
        r_rev = mgr.call_tool(
            "revise",
            {
                "task_id": r_read["task_id"],
                "target": fact_id,
                "operation": "correct",
                "replacement": {"text": "Alice leads Acme"},
                "evidence": [r_read["ref"]],
                "reason": "test",
            },
        )
        assert r_rev["status"] == "rejected"

        # 5. P1-3: step_ingest preserves step_id replay when trailing chunk is already duplicate.
        mgr_step = IngestSessionManager(graph)
        # Pre-ingest chunk 1 directly using step_ingest's computed manifest doc so chunk 1 is a duplicate.
        from mcs.core import provenance
        from mcs.core.ingest import ranges
        from mcs.stores.graph_store import REALITY
        full = ("Alice sentence. " * 120) + "\n" + ("Acme sentence. " * 120)
        parts = list(ranges(full, mgr_step._effective_chunk_chars()))
        assert len(parts) == 2
        doc_key = provenance.prepare_manifest(full, None, REALITY, None, parts).doc
        graph.ingest(
            parts[1], doc=doc_key, chunk="1",
            data={"entities": [], "facts": [], "events": []},
        )
        s0 = mgr_step.handle("t-dup", {"text": full})
        assert s0["status"] == "pending"
        s1 = mgr_step.handle(
            "t-dup",
            {"step_id": s0["step_id"], "response": {"entities": [], "facts": [], "events": []}},
        )
        assert s1["status"] == "committed"
        replay = mgr_step.handle(
            "t-dup",
            {"step_id": s0["step_id"], "response": {"entities": [], "facts": [], "events": []}},
        )
        assert replay["status"] == "committed"
    finally:
        graph.shutdown()
