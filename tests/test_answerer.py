"""Tests for final-turn answerer replacement and built-in clean final turn."""

from __future__ import annotations

import json

from mcs.core.graph import Graph
from mcs.core.llms import CallableAgentLLM, LLMCallTrace, TokenUsage
from mcs.core.request_budget import BudgetError, RequestBudget
from mcs_agent import (
    ANSWER_SYSTEM_PROMPT,
    AnswerInput,
    AnswerResult,
    Memory,
    MemoryAgent,
    build_answer_messages,
    create_agent,
)
from mcs_agent.answerer import format_context_messages
from tests.graph_helpers import counter, provider


def _trace(model: str, total: int) -> LLMCallTrace:
    return LLMCallTrace(
        model=model,
        latency_ms=1.0,
        token_usage=TokenUsage(prompt_tokens=total - 10, completion_tokens=10, total_tokens=total),
        timestamp=0.0,
        request_summary=[],
        response_summary="",
        tool_call_names=[],
    )


def _search_then_stop_llm(final_reply: str = "March 15 [R1]"):
    calls = []

    def reply(messages, tools):
        calls.append((messages, tools))
        if len(calls) == 1:
            return {
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "search", "arguments": '{"query":"workshop"}'},
                    }
                ],
                "_trace": _trace("search-model", 100),
            }
        return {
            "content": final_reply,
            "_trace": _trace("search-model", 150),
        }

    return CallableAgentLLM(reply), calls


def _seed_graph(tmp_path):
    graph = Graph(
        tmp_path / "ans.db",
        llm=provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'}),
        budget=RequestBudget(counter=counter),
    )
    graph.ingest(
        "The Workflow Optimization workshop happened on March 15, 2024.",
        doc="d1",
        data={
            "entities": [{"id": "w", "name": "Workflow Optimization", "quote": "Workflow Optimization"}],
            "facts": [
                {
                    "text": "The Workflow Optimization workshop was on March 15, 2024.",
                    "refs": ["w"],
                    "quote": "The Workflow Optimization workshop happened on March 15, 2024.",
                }
            ],
            "events": [],
        },
    )
    return graph


def test_default_final_turn_uses_clean_answer_prompt_without_extra_call(tmp_path):
    graph = _seed_graph(tmp_path)
    llm, calls = _search_then_stop_llm("March 15, 2024 [R1]")
    traces = []
    try:
        agent = MemoryAgent(
            graph,
            llm,
            max_turns=1,
            request_budget=RequestBudget(strict=False),
            on_trace=traces.append,
            preference_provider=lambda _q: ['Format dates as "Month Day, Year".', "  "],
        )
        reply = agent.chat("When was the workshop?")
        assert reply == "March 15, 2024 [R1]"
        # Exactly 1 search turn + 1 built-in final turn (zero duplicate LLM call).
        assert len(calls) == 2
        final_messages, final_tools = calls[1]
        assert final_tools == []
        assert final_messages[0]["content"] == ANSWER_SYSTEM_PROMPT
        body = json.loads(final_messages[1]["content"])
        assert body["question"] == "When was the workshop?"
        assert "Workflow Optimization" in body["context"]
        assert body["preferences"] == ['Format dates as "Month Day, Year".']
        assert traces[0].termination == "finalized"
        assert traces[0].total_tokens == 250
    finally:
        graph.shutdown()


def test_external_answerer_replaces_final_turn_without_calling_llm_twice(tmp_path):
    graph = _seed_graph(tmp_path)
    llm, calls = _search_then_stop_llm("SHOULD_NOT_BE_USED")
    captured: list[AnswerInput] = []
    traces = []

    def ext_answerer(payload: AnswerInput) -> AnswerResult:
        captured.append(payload)
        return AnswerResult(
            text="March 15, 2024 [R1] (bad [R99])",
            trace=_trace("answer-model", 60),
        )

    try:
        agent = MemoryAgent(
            graph,
            llm,
            max_turns=1,
            request_budget=RequestBudget(strict=False),
            on_trace=traces.append,
            answerer=ext_answerer,
            preference_provider=lambda _q: ['Format dates as "Month Day, Year".'],
        )
        reply = agent.chat("When was the workshop?")
        assert reply == "March 15, 2024 [R1] (bad [invalid ref])"
        # Built-in final turn LLM call was completely skipped.
        assert len(calls) == 1
        assert len(captured) == 1
        inp = captured[0]
        assert inp.termination == "finalized"
        assert inp.preferences == ('Format dates as "Month Day, Year".',)
        assert "Workflow Optimization" in inp.context
        assert isinstance(json.loads(inp.context), dict)
        assert traces[0].total_tokens == 160
        assert traces[0].used_refs == ["R1"]
    finally:
        graph.shutdown()


def test_external_answerer_handles_implicit_early_exit(tmp_path):
    graph = _seed_graph(tmp_path)
    llm, calls = _search_then_stop_llm("Draft from search turn")
    captured: list[AnswerInput] = []
    try:
        agent = MemoryAgent(
            graph,
            llm,
            max_turns=6,
            request_budget=RequestBudget(strict=False),
            answerer=lambda inp: captured.append(inp) or "External answer [R1]",
        )
        reply = agent.chat("When was the workshop?")
        assert reply == "External answer [R1]"
        assert len(captured) == 1
        assert "Workflow Optimization" in captured[0].context
        assert len(calls) == 2
    finally:
        graph.shutdown()


def test_external_answerer_failure_and_preference_failure(tmp_path):
    graph = _seed_graph(tmp_path)
    llm, _ = _search_then_stop_llm("never called")
    traces = []
    try:
        agent = MemoryAgent(
            graph,
            llm,
            max_turns=1,
            request_budget=RequestBudget(strict=False),
            on_trace=traces.append,
            preference_provider=lambda _q: (_ for _ in ()).throw(RuntimeError("pref boom")),
            answerer=lambda _inp: "",
        )
        reply = agent.chat("When was the workshop?")
        assert reply == "(Answerer failed: ValueError)"
        assert traces[0].termination == "error"
        kinds = [ev.kind for ev in traces[0].context_events]
        assert "preference_failed" in kinds
        assert "answerer_failed" in kinds
    finally:
        graph.shutdown()


def test_focus_budget_error_skips_answerer(tmp_path):
    graph = _seed_graph(tmp_path)
    called = []

    def boom_llm(_messages, _tools):
        raise BudgetError("exceeded")

    try:
        agent = MemoryAgent(
            graph,
            CallableAgentLLM(boom_llm),
            request_budget=RequestBudget(strict=False),
            answerer=lambda inp: called.append(inp) or "should not run",
        )
        reply = agent.chat("When was the workshop?")
        assert reply.startswith("(Budget guard:")
        assert called == []
    finally:
        graph.shutdown()


def test_react_mode_replaces_finalize_turn_and_strips_system():
    class FakeMemory:
        def search(self, query: str, mode: str = "keyword", universe: str = "__reality__") -> str:
            return "hit: Alice likes tea"

    turns = []

    def always_search(messages, tools):
        turns.append((messages, tools))
        return {
            "content": None,
            "tool_calls": [
                {
                    "id": f"t{len(turns)}",
                    "type": "function",
                    "function": {"name": "search", "arguments": '{"query":"tea"}'},
                }
            ],
        }

    received: list[AnswerInput] = []
    agent = MemoryAgent(
        FakeMemory(),
        always_search,
        max_turns=1,
        context_budget=4000,
        answerer=lambda inp: received.append(inp) or "Synthesized: Alice likes tea.",
        preference_provider=lambda _q: ["Be concise."],
    )
    reply = agent.chat("What does Alice like?")
    assert reply == "Synthesized: Alice likes tea."
    # Built-in finalize LLM call was skipped.
    assert len(turns) == 1
    assert len(received) == 1
    assert received[0].termination == "finalized"
    assert received[0].preferences == ("Be concise.",)
    msgs = json.loads(received[0].context)
    assert all(m["role"] != "system" for m in msgs)
    assert any(m["role"] == "tool" and "Alice likes tea" in m["content"] for m in msgs)
    assert format_context_messages([{"role": "system", "content": "sys"}]) == ""


def test_build_answer_messages_and_sdk_forwarding(tmp_path):
    msgs = build_answer_messages(
        AnswerInput(question="Q", context='{"k":"v"}', preferences=("brief",))
    )
    assert msgs[0] == {"role": "system", "content": ANSWER_SYSTEM_PROMPT}
    assert json.loads(msgs[1]["content"]) == {
        "question": "Q",
        "context": '{"k":"v"}',
        "preferences": ["brief"],
    }

    seen = []

    def fake_search(_messages, _tools):
        return {"content": "Raw", "_trace": _trace("search", 20)}

    def ext_answerer(inp: AnswerInput) -> str:
        seen.append(inp)
        return f"Wrapped:{','.join(inp.preferences)}"

    agent = create_agent(
        ":memory:",
        llm=CallableAgentLLM(fake_search),
        budget=RequestBudget(strict=False),
        answerer=ext_answerer,
        preference_provider=lambda _q: ["brief"],
    )
    try:
        assert agent.chat("hi") == "Wrapped:brief"
        assert len(seen) == 1
    finally:
        agent.memory.shutdown()

    with Memory(
        tmp_path / "mem.db",
        llm=CallableAgentLLM(fake_search),
        budget=RequestBudget(strict=False),
        answerer=ext_answerer,
        preference_provider=lambda _q: ["formal"],
    ) as mem:
        assert mem.query("hello") == "Wrapped:formal"
        assert len(seen) == 2


def test_answerer_prompt_abstains_instead_of_substituting_neighbors():
    assert "false or mismatched premise, polarity, or actor" in ANSWER_SYSTEM_PROMPT
    assert "reject that mismatch first" in ANSWER_SYSTEM_PROMPT
    assert "abstain plainly on that requested item first" in ANSWER_SYSTEM_PROMPT
    assert "do not substitute related neighbor facts" in ANSWER_SYSTEM_PROMPT
    assert "give the best-supported ordered answer or summary directly first" in ANSWER_SYSTEM_PROMPT
