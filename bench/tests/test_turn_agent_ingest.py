"""Offline unit tests for eval_existing_graph.split_evidence_ids and turn_agent_ingest."""

from __future__ import annotations

import json
from types import SimpleNamespace

from bench.locomo.native_eval import split_evidence_ids, summarize
from bench.locomo.turn_agent_ingest import (
    run_turn_agent,
    validate_and_commit_turn,
)
from mcs.core import provenance
from mcs.core.graph import Graph
from mcs.core.ingest import verbatim_alias_in_text
from mcs.stores.graph_store import REALITY


def _resp(tool_calls, p=100, c=30):
    return SimpleNamespace(
        content="",
        tool_calls=tool_calls,
        trace=SimpleNamespace(token_usage=SimpleNamespace(prompt_tokens=p, completion_tokens=c)),
    )


def test_split_evidence_ids_handles_all_known_malformed_shapes():
    assert split_evidence_ids(["D8:6; D9:17"]) == ["D8:6", "D9:17"]
    assert split_evidence_ids(["D1:18", "D", "D1:20"]) == ["D1:18", "D1:20"]
    assert split_evidence_ids(["D:11:26"]) == ["D11:26"]
    assert split_evidence_ids(["D9:1 D4:4 D4:6"]) == ["D9:1", "D4:4", "D4:6"]
    summary = summarize(
        [
            {
                "category": 1,
                "score": 1.0,
                "tokens": 100,
                "seconds": 1.0,
                "gold_turns": ["D8:6; D9:17"],
                "read_turns": ["D8:6"],
            }
        ]
    )
    assert summary["overall"]["evidence_recall"] == 0.5
    assert summary["overall"]["all_evidence_read"] == 0.0


def test_verbatim_alias_blocks_ascii_substring_car_in_caroline():
    assert not verbatim_alias_in_text("Car", "Speaker P1 (Caroline): Hi!")
    assert verbatim_alias_in_text("Caro", "Speaker P2 (Melanie): Hi, Caro!")
    assert verbatim_alias_in_text("Mel", "Speaker P1 (Caroline): Thanks, Mel!")


def test_turn_agent_prevents_merge_name_pollution_and_self_corrects():
    g = Graph(":memory:")
    try:
        turn0 = "[1:00 pm on 2 May, 2023] Speaker P1 (Alice): Hi B!\n"
        turn1 = "[1:00 pm on 2 May, 2023] Speaker P2 (Bob): Thanks, Alice!\n"
        original, doc_key = provenance.manifest(
            g.store, turn0 + turn1, "session_1", REALITY, None, [turn0, turn1]
        )
        # Seed existing Alice and Bob (Bob owns alias 'b').
        with g.store.write():
            alice = g.store.entity(REALITY, "Alice", "speaker", ["s0", "a"], [])
            bob = g.store.entity(REALITY, "Bob", "speaker", ["s0", "b"], ["B"])

        # Linking existing_id with a different name must NOT copy 'Alice's friend' into aliases.
        committed, errs = validate_and_commit_turn(
            g,
            doc_key,
            "0",
            turn0,
            (original, 0),
            {
                "entities": [
                    {
                        "existing_id": alice,
                        "name": "Alice's friend",
                        "quote": "Speaker P1 (Alice)",
                    }
                ],
                "new_aliases": [],
                "facts": [],
                "events": [],
            },
        )
        assert not errs and committed is not None
        alice_aliases = [r[0] for r in g.store.rows("SELECT name FROM aliases WHERE entity=?", alice)]
        assert alice_aliases == ["alice"]

        # Agent first tries assigning 'B' to Alice -> blocked by cross-turn conflict -> retries cleanly.
        step_idx = 0

        class RetryModel:
            def chat(self, messages, tools):
                nonlocal step_idx
                step_idx += 1
                if step_idx == 1:
                    return _resp(
                        [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "commit_turn",
                                    "arguments": json.dumps(
                                        {
                                            "entities": [
                                                {"existing_id": alice, "quote": "Alice"},
                                                {"existing_id": bob, "quote": "Bob"},
                                            ],
                                            "new_aliases": [
                                                {"owner_ref": alice, "alias": "B", "reason": "bad"}
                                            ],
                                            "facts": [],
                                            "events": [],
                                        }
                                    ),
                                },
                            }
                        ]
                    )
                return _resp(
                    [
                        {
                            "id": "c2",
                            "type": "function",
                            "function": {
                                "name": "commit_turn",
                                "arguments": json.dumps(
                                    {
                                        "entities": [
                                            {"existing_id": alice, "quote": "Alice"},
                                            {"existing_id": bob, "quote": "Bob"},
                                        ],
                                        "new_aliases": [],
                                        "facts": [
                                            {
                                                "text": "Bob thanked Alice.",
                                                "refs": [alice, bob],
                                                "quote": "Speaker P2 (Bob): Thanks, Alice!",
                                            }
                                        ],
                                        "events": [],
                                    }
                                ),
                            },
                        }
                    ]
                )

        rec = run_turn_agent(
            g, RetryModel(), "P1=Alice, P2=Bob", [turn0.strip()], turn1, "session_1", doc_key, "1", (original, len(turn0))
        )
        assert rec["termination"] == "committed"
        assert rec["validation_retries"] == 1
        assert len(rec["commit"]["facts_written"]) == 1
        assert [r[0] for r in g.store.rows("SELECT name FROM aliases WHERE entity=?", alice)] == ["alice"]

        # Reject non-temporal event time matching entity name or pronoun.
        bad_ev, ev_errs = validate_and_commit_turn(
            g,
            doc_key,
            "2",
            "[1:00 pm on 2 May, 2023] Speaker P1 (Alice): Alice met them.\n",
            (original, len(turn0) + len(turn1)),
            {
                "entities": [{"existing_id": alice, "quote": "Alice"}],
                "new_aliases": [],
                "facts": [],
                "events": [
                    {
                        "text": "Alice met them.",
                        "refs": [alice],
                        "quote": "Alice met them.",
                        "time": "Alice",
                        "date": None,
                    }
                ],
            },
        )
        assert bad_ev is None and any("not a concise temporal expression" in e for e in ev_errs)
    finally:
        g.shutdown()


def test_turn_agent_forces_commit_on_final_step_and_rejects_clause_time():
    g = Graph(":memory:")
    try:
        turn0 = "[1:00 pm on 2 May, 2023] Speaker P1 (Alice): It so fun! See you.\n"
        original, doc_key = provenance.manifest(g.store, turn0, "s1", REALITY, None, [turn0])
        seen_tool_lists = []

        class SearchThenCommit:
            def chat(self, messages, tools):
                seen_tool_lists.append([t["function"]["name"] for t in tools])
                if len(seen_tool_lists) == 1:
                    return _resp(
                        [
                            {
                                "id": "s1",
                                "type": "function",
                                "function": {"name": "search", "arguments": '{"query":"Alice"}'},
                            }
                        ]
                    )
                return _resp(
                    [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "commit_turn",
                                "arguments": json.dumps(
                                    {
                                        "entities": [],
                                        "new_aliases": [],
                                        "facts": [],
                                        "events": [],
                                        "skip_reason": "greeting",
                                    }
                                ),
                            },
                        }
                    ]
                )

        rec = run_turn_agent(
            g,
            SearchThenCommit(),
            "P1=Alice",
            [],
            turn0,
            "s1",
            doc_key,
            "0",
            (original, 0),
            known_participants=[{"participant_label": "P1", "name": "Alice", "existing_id": "E1"}],
            max_steps=2,
        )
        assert rec["termination"] == "committed"
        assert seen_tool_lists[1] == ["commit_turn"]

        bad_ev, errs = validate_and_commit_turn(
            g,
            doc_key,
            "1",
            turn0,
            (original, 0),
            {
                "entities": [{"local_id": "a", "name": "Alice", "quote": "Alice"}],
                "new_aliases": [],
                "facts": [],
                "events": [
                    {
                        "text": "Alice had fun.",
                        "refs": ["a"],
                        "quote": "It so fun!",
                        "time": "It so fun!",
                        "date": None,
                    }
                ],
            },
        )
        assert bad_ev is None and any("concise temporal expression" in e for e in errs)
    finally:
        g.shutdown()
