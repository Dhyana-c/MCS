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
    assert "presented_refs" not in att.coverage_summary()
    assert "verified_refs" not in att.coverage_summary()
    att.mark_ref_state("R1", "presented")
    assert att.ref_states["R1"] == "presented"
    assert att.coverage_summary()["presented_refs"] == 1
    assert "verified_refs" not in att.coverage_summary()
    att.mark_ref_state("R1", "read")
    assert att.ref_states["R1"] == "presented"
    att.mark_ref_state("R1", "verified")
    assert att.ref_states["R1"] == "verified"
    assert att.coverage_summary()["verified_refs"] == 1
    assert "presented_refs" not in att.coverage_summary()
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


def test_metacognition_external_answerer_separates_presented_from_verified():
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
        cov = captured["ctx"]["coverage"]
        assert cov["presented_refs"] >= 1
        assert "verified_refs" not in cov
    finally:
        agent.memory.shutdown()


def test_cache_pointer_does_not_advance_raw_presentation_progress():
    body = "Start marker. " + "".join(f"Routine detail item {i} logged. " for i in range(120)) + "End marker."
    llm = provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'})
    agent = create_agent(":memory:", llm=llm, budget=RequestBudget(strict=False), metacognition=True)
    try:
        sid = agent.memory.ingest_document(body, "long_doc")[0]["source"]
        state = QueryState(attention=Attention("End marker"), metacognition=True)
        read_call = action("read_source", node_id=sid, scope="document")["tool_calls"][0]
        state.execute(agent, read_call, [], turn=1)
        root = state.recent[-1]
        full_len = len(state.records[root].text)
        assert full_len > 3300

        # Turn 1: only a prefix is actually delivered and admitted.
        state.project(1600)
        state.admitted(1)
        shown_t1 = sum(b - a for a, b in state.shown_intervals[root])
        assert 0 < shown_t1 < full_len
        assert root not in state.full_presented
        assert state.attention.ref_states[root] == "read"

        # Turn 2: repeat read returns a short cache hint; formally admitting ONLY that hint
        # (without re-projecting full root) MUST NOT advance raw presentation progress!
        state.recent.clear()
        state.execute(agent, read_call, [], turn=2)
        dup1 = state.recent[-1]
        assert f"offset={shown_t1}" in state.records[dup1].preview()
        state.project(4000, keys=[dup1])
        state.admitted(2)
        assert sum(b - a for a, b in state.shown_intervals[root]) == shown_t1
        assert root not in state.full_presented
        assert state.attention.ref_states[root] == "read"

        # Turn 3: third repeat MUST still report the exact remaining offset.
        state.recent.clear()
        state.execute(agent, read_call, [], turn=3)
        dup2 = state.recent[-1]
        assert f"{shown_t1}/{full_len}" in state.records[dup2].preview()
        assert f"offset={shown_t1}" in state.records[dup2].preview()
        proj3 = json.loads(state.project(4000, keys=[dup2]))
        assert f"offset={shown_t1}" in proj3["read_hint"]
        assert "already shown in full" not in proj3["read_hint"]

        # Non-contiguous restore leaves middle gap uncovered!
        tail_off = shown_t1 + 400
        state.recent.clear()
        state.execute(agent, action("restore", ref=root, offset=tail_off)["tool_calls"][0], [], turn=4)
        tail_ref = state.recent[-1]
        state.project(8000, keys=[tail_ref])
        state.admitted(4)
        assert root not in state.full_presented
        st = state._presentation_status(root)
        assert st is not None and st[0] == "partial" and st[3] == shown_t1

        # Restore the middle gap [shown_t1, tail_off) and admit -> now full_presented!
        state.recent.clear()
        state.execute(agent, action("restore", ref=root, offset=shown_t1)["tool_calls"][0], [], turn=5)
        gap_ref = state.recent[-1]
        state.project(8000, keys=[gap_ref])
        state.admitted(5)
        assert root in state.full_presented
        assert state.attention.ref_states[root] == "presented"
    finally:
        agent.memory.shutdown()


def test_partial_overlap_and_folded_views_do_not_falsely_complete_raw_presentation():
    repeated = "Start. " + ("Repeated log line entry. " * 140) + "Finish."
    llm = provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'})
    agent = create_agent(":memory:", llm=llm, budget=RequestBudget(strict=False), metacognition=True)
    try:
        sid_fold = agent.memory.ingest_document(repeated, "folded_doc")[0]["source"]
        state = QueryState(attention=Attention("Finish"), metacognition=True)
        read_fold = action("read_source", node_id=sid_fold, scope="document")["tool_calls"][0]
        state.execute(agent, read_fold, [], turn=1)
        rf = state.recent[-1]
        assert state.records[rf].preview() != state.records[rf].text
        state.project(4000)
        state.admitted(1)
        # Folded display was shown, but raw unmodified offsets were NOT literally delivered.
        assert rf not in state.full_presented
        assert rf in state.folded_presented
        assert state.attention.ref_states[rf] == "read"
        state.execute(agent, read_fold, [], turn=2)
        dup_f = state.recent[-1]
        assert "folded form" in state.records[dup_f].preview()

        # Partial overlap read_source returns a synthetic delta display (`rec.display != None`).
        long_text = "".join(f"Segment sentence number {i} with distinct content. " for i in range(110))
        sid_ov = agent.memory.ingest_document(long_text, "ov_doc")[0]["source"]
        state.recent.clear()
        c1 = action("read_source", node_id=sid_ov, scope="document", start=0)["tool_calls"][0]
        state.execute(agent, c1, [], turn=3)
        r1 = state.recent[-1]
        state.project(1200, keys=[r1])
        state.admitted(3)
        assert r1 not in state.full_presented
        shown_r1 = sum(b - a for a, b in state.shown_intervals[r1])

        # Fully covered overlap_dedup pointer must keep r1 partial when admitted alone.
        state.recent.clear()
        c2 = action("read_source", node_id=sid_ov, scope="document", start=200)["tool_calls"][0]
        state.execute(agent, c2, [], turn=4)
        r2 = state.recent[-1]
        assert r2 != r1
        state.project(4000, keys=[r2])
        state.admitted(4)
        assert r2 not in state.full_presented
        assert r1 not in state.full_presented
        assert sum(b - a for a, b in state.shown_intervals[r1]) == shown_r1
        assert state.attention.ref_states[r1] == "read"

        # True partial-overlap delta display (`rec.display != None`) must not stamp full_presented.
        state.recent.clear()
        c3 = action("read_source", node_id=sid_ov, scope="document", start=2500)["tool_calls"][0]
        state.execute(agent, c3, [], turn=5)
        r3 = state.recent[-1]
        if state.records[r3].display is not None:
            state.project(8000, keys=[r3])
            state.admitted(5)
            assert r3 not in state.full_presented
            assert r1 not in state.full_presented
    finally:
        agent.memory.shutdown()


def test_project_has_no_side_effect_across_toolarge_retries():
    body = "Alpha record. " + "".join(f"Distinct padding clause number {i}. " for i in range(110)) + "Tail record."
    llm = provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'})
    agent = create_agent(":memory:", llm=llm, budget=RequestBudget(strict=False), metacognition=True)
    try:
        sid = agent.memory.ingest_document(body, "retry_doc")[0]["source"]
        state = QueryState(attention=Attention("Tail record"), metacognition=True)
        read_call = action("read_source", node_id=sid, scope="document")["tool_calls"][0]
        state.execute(agent, read_call, [], turn=1)
        root = state.recent[-1]
        state.prepare_review(final=True)

        # Discarded large projection must NOT mutate ref_states or shown_intervals.
        state.project(12000)
        assert state.attention.ref_states[root] == "read"
        assert root not in state.full_presented
        assert root not in state.shown_intervals

        # Retried smaller projection actually fits only a prefix and is accepted.
        state.project(1600)
        state.admitted(1)
        assert state.attention.ref_states[root] == "read"
        assert root not in state.full_presented
        covered = sum(b - a for a, b in state.shown_intervals[root])
        assert 0 < covered < len(state.records[root].text)
    finally:
        agent.memory.shutdown()


def test_coverage_and_self_check_report_untruncated_unseen_doc_count():
    att = Attention("compare all stages")
    att.total_docs = 15
    att.record_doc_meta("R1", {"S1": {"doc": "d1", "doc_seq": 1, "total_docs": 15}}, is_read=True)
    cov = att.coverage_summary()
    assert len(cov["docs_unseen"]) == 8
    assert cov["docs_unseen_count"] == 14
    state = QueryState(attention=att, metacognition=True)
    state.records["R1"] = type("DummyRec", (), {"duplicate_read": False, "label": "search "})()
    sc = state.self_check_summary()
    assert sc["unseen_docs"] == 14


def test_metacognition_state_hint_policy_separation():
    requests = []
    seen_tools = []
    replies = iter([])

    def respond(payload):
        requests.append(json.dumps(payload, ensure_ascii=False))
        seen_tools.append([t["function"]["name"] for t in (payload.get("tools") or [])])
        return next(replies)

    # Mode "state": pure objective memory_state, no legend, no imperatives, no tool gating.
    agent_s = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        metacognition_mode="state",
        max_turns=8,
    )
    try:
        sid = agent_s.memory.ingest(
            "Sealed crate verified at Gate West.",
            data=dict(entities=[], facts=[], events=[]),
        )["source"]
        s_call = action("search", query="crate")
        r_call = action("read_source", node_id=sid)
        replies = iter([r_call, s_call, s_call, {"content": "Gate West."}])
        agent_s.chat("Where is the crate?")
        assert agent_s.metacognition_mode == "state"
        assert "memory_state" in requests[1]
        assert "memory_state reports objective query progress" not in requests[0]
        assert "self_check" not in requests[3]
        assert "Stop searching" not in requests[3]
        assert "do NOT re-read" not in requests[3]
        assert "search" in seen_tools[3]
    finally:
        agent_s.memory.shutdown()

    # Mode "hint": neutral legend added, still no imperatives or tool gating.
    requests.clear()
    seen_tools.clear()
    agent_h = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        metacognition_mode="hint",
        max_turns=8,
    )
    try:
        sid = agent_h.memory.ingest(
            "Sealed crate verified at Gate East.",
            data=dict(entities=[], facts=[], events=[]),
        )["source"]
        s_call = action("search", query="crate")
        r_call = action("read_source", node_id=sid)
        replies = iter([r_call, s_call, s_call, {"content": "Gate East."}])
        agent_h.chat("Where is the crate?")
        assert agent_h.metacognition_mode == "hint"
        assert "memory_state reports objective query progress" in requests[0]
        assert "memory_state" in requests[1]
        assert "Stop searching" not in requests[3]
        assert "search" in seen_tools[3]
    finally:
        agent_h.memory.shutdown()

    # Legacy bool metacognition=True maps cleanly to "policy".
    requests.clear()
    agent_p = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        metacognition=True,
        max_turns=6,
    )
    try:
        assert agent_p.metacognition_mode == "policy"
        sid = agent_p.memory.ingest(
            "Crate at Gate North.",
            data=dict(entities=[], facts=[], events=[]),
        )["source"]
        replies = iter([action("read_source", node_id=sid), {"content": "Gate North."}])
        agent_p.chat("Crate?")
        assert "self_check" in requests[1]
        assert "memory_state" not in requests[1]
    finally:
        agent_p.memory.shutdown()


def test_memory_state_reports_untruncated_unread_candidates():
    state = QueryState(attention=Attention("alpha beta"), metacognition_mode="state")
    state.records["R1"] = type("DummyRec", (), {"duplicate_read": False, "label": "search "})()
    state.candidates["main"] = [
        {"source": f"S{i}", "document": f"doc_{i}", "preview": f"alpha beta item {i}"}
        for i in range(7)
    ]
    assert len(state.hints()) == 4
    ms = state.memory_state_summary()
    assert ms is not None and ms["unread_candidates"] == 7
