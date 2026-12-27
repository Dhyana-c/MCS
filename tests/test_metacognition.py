"""Metacognitive self-check, verified knowledge state, and repeat-read convergence tests."""

from __future__ import annotations

import json

from mcs import RequestBudget
from mcs.core.adapters import SourceUnit
from mcs_agent import create_agent
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState
from tests.graph_helpers import action, provider


def test_verified_state_promotes_monotonically_and_reports_in_coverage():
    att = Attention("shipment status")
    att.total_docs = 2
    att.record_doc_meta("R1", {"S1": {"doc": "d1", "doc_seq": 1, "total_docs": 2}}, is_read=True)
    assert att.ref_states["R1"] == "read"
    assert "verified_refs" not in att.coverage_summary()
    att.mark_ref_state("R1", "verified")
    assert att.ref_states["R1"] == "verified"
    assert att.coverage_summary()["verified_refs"] == 1
    att.mark_ref_state("R1", "read")
    assert att.ref_states["R1"] == "verified"
    att.mark_ref_state("R1", "consolidated")
    assert att.ref_states["R1"] == "consolidated"
    assert att.coverage_summary()["consolidated_refs"] == 1


def test_metacognition_read_hint_avoids_restore_inducement_and_flags_repeat_streak():
    traces = []
    requests = []
    replies = iter([])

    def respond(messages):
        requests.append(json.dumps(messages, ensure_ascii=False))
        return next(replies)

    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        metacognition=True,
        on_trace=traces.append,
        max_turns=8,
    )
    try:
        sid = agent.memory.ingest(
            "Sealed crate verified at Gate North.",
            data=dict(entities=[], facts=[], events=[]),
        )["source"]
        call = action("read_source", node_id=sid)
        replies = iter([call, call, call, {"content": "Gate North."}])
        agent.chat("Where is the sealed crate?")

        # After 1st duplicate (turn 2 -> request index 2), read_hint forbids restore nudge.
        assert "do NOT re-read or restore it" in requests[2]
        assert "Use restore(ref=" not in requests[2]
        # After 2nd consecutive duplicate-only turn (turn 3 -> request index 3), self_check flags stalled_repeat.
        assert "stalled_repeat" in requests[3]
        assert "consecutive turns" in requests[3]
        assert any(e.kind == "dup_read_streak" for e in traces[0].context_events)
    finally:
        agent.memory.shutdown()


def test_metacognition_converges_without_waiting_seven_turns_when_no_unseen_docs():
    traces = []
    replies = iter([])

    agent = create_agent(
        ":memory:",
        llm=provider(lambda _: next(replies)),
        budget=RequestBudget(strict=False),
        metacognition=True,
        on_trace=traces.append,
        max_turns=10,
    )
    try:
        sid = agent.memory.ingest(
            "Crate status is closed.",
            data=dict(entities=[], facts=[], events=[]),
        )["source"]
        call = action("read_source", node_id=sid)
        # 1 fresh read + 3 duplicate reads -> converges to final turn automatically.
        replies = iter([call, call, call, call, {"content": "Closed."}])
        reply = agent.chat("What is the crate status?")
        assert "Closed" in reply
        # Total LLM calls: 1 read + 3 dup + 1 final (5 <= 6), never burning max_turns=10.
        assert len(traces[0].llm_calls) == 5
        assert traces[0].termination == "finalized"
    finally:
        agent.memory.shutdown()


def test_metacognition_does_not_prematurely_stop_when_unseen_docs_remain():
    traces = []
    requests = []
    replies = iter([])

    def respond(payload):
        sys_txt = payload["messages"][0]["content"] if payload.get("messages") else ""
        if "Extract only verbatim-grounded content" in sys_txt:
            return {"content": '{"entities":[],"facts":[],"events":[]}'}
        requests.append(json.dumps(payload, ensure_ascii=False))
        return next(replies)

    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        metacognition=True,
        on_trace=traces.append,
        max_turns=8,
    )
    try:
        s1 = agent.memory.ingest_document("First stage notes.", "stage_1")[0]["source"]
        agent.memory.ingest_document("Second stage notes.", "stage_2")
        agent.memory.build_catalog()
        call = action("read_source", node_id=s1)
        replies = iter([call, call, call, call, {"content": "Only saw stage 1."}])
        agent.chat("Summarize both stages.")
        # After 2 duplicate turns (request 3), tools remain open and unseen stage 2 is surfaced.
        assert "unseen stages" in requests[3]
        assert "stalled_repeat" in requests[3]
        assert '"unseen_docs":1' in requests[3] or '\\"unseen_docs\\":1' in requests[3]
        # After a 3rd consecutive stall, the hard stalled>=3 cap stops spinning cleanly.
        assert len(traces[0].llm_calls) == 5
        assert traces[0].termination == "finalized"
    finally:
        agent.memory.shutdown()


def test_metacognition_enables_unit_provenance_and_restore_verified_promotion():
    body = (
        "Planner:\n"
        + "".join(f"Routine item {i}. " for i in range(46))
        + "\nDispatcher:\n"
        + "".join(f"Note {i}. " for i in range(10))
        + "North shipment cancelled."
    )

    class Transcript:
        def segment(self, text):
            pos = text.index("Dispatcher:")
            return [
                SourceUnit(0, pos, role="planner", seq_id=0),
                SourceUnit(pos, len(text), role="dispatcher", seq_id=4, anchor_time="2025-08-01"),
            ]

    llm = provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'})
    agent = create_agent(":memory:", llm=llm, budget=RequestBudget(strict=False), metacognition=True)
    try:
        sid = agent.memory.ingest_document(body, "dispatch")[0]["source"]
        agent.memory.build_catalog(adapter=Transcript())
        state = QueryState(attention=Attention("North shipment"), metacognition=True)
        call = action("read_source", node_id=sid, scope="document")["tool_calls"][0]
        state.execute(agent, call, [])
        ref = state.recent[-1]
        assert state.attention.ref_states[ref] == "read"
        # Restoring promotes the canonical read ref to verified.
        state.execute(agent, action("restore", ref=ref, offset=0)["tool_calls"][0], [])
        assert state.attention.ref_states[ref] == "verified"
        state.prepare_review(final=True)
        item = json.loads(state.project(550))["observations"][0]
        assert item["excerpt_context"] == {"speaker": "dispatcher", "turn": 4, "time": "2025-08-01"}
    finally:
        agent.memory.shutdown()


def test_metacognition_off_keeps_default_prompt_and_payload_clean():
    requests = []
    replies = iter([])

    def respond(messages):
        requests.append(json.dumps(messages, ensure_ascii=False))
        return next(replies)

    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
    )
    try:
        sid = agent.memory.ingest(
            "Sealed crate.", data=dict(entities=[], facts=[], events=[])
        )["source"]
        replies = iter([action("read_source", node_id=sid), {"content": "Sealed."}])
        agent.chat("Crate?")
        assert agent.metacognition is False
        assert "self_check" not in requests[0]
        assert "self_check" not in requests[1]
    finally:
        agent.memory.shutdown()


def test_metacognition_brakes_redundant_search_and_promotes_verified_with_external_answerer():
    traces = []
    seen_tools = []
    captured = {}
    replies = iter([])

    def respond(payload):
        seen_tools.append([t["function"]["name"] for t in (payload.get("tools") or [])])
        return next(replies)

    def ext_answer(ans_in):
        captured["ctx"] = json.loads(ans_in.context)
        return "Verified gate answer."

    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        metacognition=True,
        answerer=ext_answer,
        on_trace=traces.append,
        max_turns=8,
    )
    try:
        sid = agent.memory.ingest(
            "Sealed crate verified at Gate South.",
            data=dict(entities=[], facts=[], events=[]),
        )["source"]
        s_call = action("search", query="crate")
        r_call = action("read_source", node_id=sid)
        # 1 read -> 2 redundant searches (same source ID) -> turn 3 drops search from tools -> final.
        replies = iter([r_call, s_call, s_call, {"content": "unused"}])
        reply = agent.chat("Where is the crate?")
        assert reply == "Verified gate answer."
        # After 2 search turns adding no new unread source IDs, search is temporarily removed.
        assert "search" in seen_tools[1]
        assert "search" not in seen_tools[3]
        assert any(e.kind == "search_no_new_streak" for e in traces[0].context_events)
        assert traces[0].termination == "implicit" or traces[0].termination == "finalized"
    finally:
        agent.memory.shutdown()


def test_metacognition_external_answerer_populates_verified_refs_with_catalog():
    captured = {}
    replies = iter([])

    def respond(payload):
        sys_txt = payload["messages"][0]["content"] if payload.get("messages") else ""
        if "Extract only verbatim-grounded content" in sys_txt:
            return {"content": '{"entities":[],"facts":[],"events":[]}'}
        return next(replies)

    def ext_answer(ans_in):
        captured["ctx"] = json.loads(ans_in.context)
        return "Done."

    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        metacognition=True,
        answerer=ext_answer,
        max_turns=6,
    )
    try:
        sid = agent.memory.ingest_document("Order 99 confirmed.", "orders")[0]["source"]
        agent.memory.build_catalog()
        replies = iter([action("read_source", node_id=sid), {"content": "Order 99."}])
        agent.chat("Status of order 99?")
        assert captured["ctx"]["coverage"]["verified_refs"] >= 1
    finally:
        agent.memory.shutdown()
