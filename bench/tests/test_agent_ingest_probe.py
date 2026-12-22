"""Offline unit tests for bench.locomo.agent_ingest_probe."""

from __future__ import annotations

import json
from types import SimpleNamespace

from bench.locomo.agent_ingest_probe import (
    apply_gate_only,
    audit_graph,
    build_contextual_extract_prompt,
    collect_alias_candidates,
    strip_aliases,
    verify_aliases_with_agent,
)
from mcs.core.graph import Graph
from mcs.stores.graph_store import REALITY


def _fake_response(tool_calls, prompt_tokens=100, completion_tokens=20):
    return SimpleNamespace(
        content="",
        tool_calls=tool_calls,
        trace=SimpleNamespace(
            token_usage=SimpleNamespace(
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
            )
        ),
    )


def test_strip_aliases_and_contextual_prompt_boundary():
    data = {
        "entities": [
            {"id": "a", "name": "Alice", "quote": "Alice: Hi, Bob!", "aliases": ["Bob", "Alice", " "]},
            {"id": "b", "name": "Bob", "quote": "Alice: Hi, Bob!", "aliases": ["B"]},
        ],
        "facts": [],
        "events": [],
    }
    sanitized, raw = strip_aliases(data)
    assert all(e["aliases"] == [] for e in sanitized["entities"])
    assert raw == {"a": ["Bob", "Alice"], "b": ["B"]}
    prompt = build_contextual_extract_prompt("CUR", "PREV", [{"id": "E1", "name": "Bob"}])
    assert "【参考：图中已有实体" in prompt
    assert "【参考：紧邻前文尾段" in prompt
    assert prompt.endswith("【当前片段（所有实体、事实、事件的 quote 必须逐字连续来自此片段内）】\nCUR")


def test_collect_alias_candidates_flags_same_chunk_and_cross_chunk_conflicts():
    g = Graph(":memory:")
    try:
        with g.store.write():
            alice = g.store.entity(REALITY, "Alice", "speaker", ["s1", "a"], ["Al"])
            bob = g.store.entity(REALITY, "Bob", "listener", ["s1", "b"], ["B"])
        entities = [
            {"id": "a", "name": "Alice", "quote": "Alice: Hi B!"},
            {"id": "b", "name": "Bob", "quote": "Alice: Hi B!"},
        ]
        raw = {"a": ["B", "Ghost", "Alice"], "b": ["B"]}
        refs = {"a": alice, "b": bob}
        dropped, auto_ok, pending = collect_alias_candidates(
            "Alice: Hi B!", entities, raw, refs, g.store, verify_scope="all-new"
        )
        assert [d["alias"] for d in dropped] == ["Ghost"]
        assert auto_ok == []
        # Both Bob and Alice claim "B" in this chunk, so both are queued for conflict resolution.
        assert len(pending) == 2
        by_owner = {p["proposed_owner_id"]: p for p in pending}
        assert set(by_owner) == {alice, bob}
        assert by_owner[bob]["flags"] == ["same_chunk_multiple_owners"]
        assert by_owner[bob]["already_on_owner"] is True
        assert set(by_owner[alice]["flags"]) == {
            "same_chunk_multiple_owners",
            "already_owned_by_other_entity",
        }
        gate = apply_gate_only(pending)
        assert all(item["action"] == "reject" for item in gate)
    finally:
        g.shutdown()


def test_collect_alias_candidates_blocks_substring_and_pronouns():
    g = Graph(":memory:")
    try:
        with g.store.write():
            caroline = g.store.entity(REALITY, "Caroline", "speaker", ["s1", "c"], [])
        dropped, auto_ok, pending = collect_alias_candidates(
            "Speaker P1 (Caroline): They are great.",
            [{"id": "c", "name": "Caroline", "quote": "Caroline"}],
            {"c": ["Car", "They"]},
            {"c": caroline},
            g.store,
            verify_scope="all-new",
        )
        assert auto_ok == [] and pending == []
        reasons = {d["alias"]: d["reason"] for d in dropped}
        assert reasons == {
            "Car": "not_verbatim_in_chunk",
            "They": "generic_pronoun_or_determiner",
        }
    finally:
        g.shutdown()


def test_verify_agent_queries_graph_and_reassigns_or_rejects_conflicts():
    g = Graph(":memory:")
    try:
        with g.store.write():
            alice = g.store.entity(REALITY, "Alice", "speaker", ["s1", "a"], [])
            bob = g.store.entity(REALITY, "Bob", "listener", ["s1", "b"], [])

        calls = []

        class ScriptedModel:
            def chat(self, messages, tools):
                calls.append(len(messages))
                if len(calls) == 1:
                    return _fake_response(
                        [
                            {
                                "id": "t1",
                                "type": "function",
                                "function": {
                                    "name": "search",
                                    "arguments": json.dumps({"query": "Bob"}),
                                },
                            }
                        ]
                    )
                return _fake_response(
                    [
                        {
                            "id": "t2",
                            "type": "function",
                            "function": {
                                "name": "submit_alias_decisions",
                                "arguments": json.dumps(
                                    {
                                        "decisions": [
                                            {
                                                "item_id": "c0",
                                                "action": "assign",
                                                "owner_id": bob,
                                                "reason": "Alice addresses Bob as B.",
                                            },
                                            {
                                                "item_id": "c1",
                                                "action": "assign",
                                                "owner_id": "E_BOGUS",
                                                "reason": "invalid",
                                            },
                                        ]
                                    }
                                ),
                            },
                        }
                    ]
                )

        pending = [
            {
                "item_id": "c0",
                "alias": "B",
                "normalized": "b",
                "proposed_owner_id": alice,
                "proposed_owner_name": "Alice",
                "proposed_quote": "Alice: Hi B!",
                "flags": [],
                "other_chunk_owners": [],
                "existing_db_owners": [],
                "already_on_owner": False,
            },
            {
                "item_id": "c1",
                "alias": "Buddy",
                "normalized": "buddy",
                "proposed_owner_id": alice,
                "proposed_owner_name": "Alice",
                "proposed_quote": "Alice: Hi Buddy!",
                "flags": [],
                "other_chunk_owners": [],
                "existing_db_owners": [],
                "already_on_owner": False,
            },
        ]
        res = verify_aliases_with_agent(
            g, ScriptedModel(), "Alice: Hi B! Hi Buddy!", "", "s1", "0", pending, {"a": alice, "b": bob}
        )
        assert res["termination"] == "submitted"
        assert res["tool_counts"] == {"search": 1, "submit_alias_decisions": 1}
        assert res["decisions"][0]["action"] == "assign"
        assert res["decisions"][0]["owner_id"] == bob
        # Invalid owner ID must fail closed.
        assert res["decisions"][1]["action"] == "reject"
        assert res["decisions"][1]["reason"].startswith("invalid_owner_id")

        audit = audit_graph(g, {"alice": {"alice", "p1"}, "bob": {"bob", "p2", "b"}})
        assert audit["participant_counts"] == {"alice": 1, "bob": 1}
    finally:
        g.shutdown()
