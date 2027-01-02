"""Structured answers from a ``MemoryAgent`` without changing the ``chat()`` contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mcs_agent.trace import ChatTrace


@dataclass(frozen=True)
class AgentAnswer:
    """One completed ``MemoryAgent`` turn: the reply plus how it ended and what it cost."""

    text: str
    termination: str
    used_refs: tuple[str, ...]
    llm_calls: int
    total_tokens: int | None
    latency_ms: float
    trace: ChatTrace | None

    def __str__(self) -> str:
        return self.text


def ask(agent: Any, question: str) -> AgentAnswer:
    """Run ``agent.chat`` once and return its trace alongside the text.

    The trace is captured through the agent's existing ``on_trace`` callback, which is restored
    afterwards; an installed callback keeps receiving every trace.
    """
    captured: list[ChatTrace] = []
    previous = agent.on_trace

    def _capture(trace: ChatTrace) -> None:
        captured.append(trace)
        if previous is not None:
            previous(trace)

    agent.on_trace = _capture
    try:
        text = agent.chat(question)
    finally:
        agent.on_trace = previous
    trace = captured[-1] if captured else None
    return AgentAnswer(
        text=text,
        termination=trace.termination if trace else "",
        used_refs=tuple(trace.used_refs) if trace else (),
        llm_calls=len(trace.llm_calls) if trace else 0,
        total_tokens=trace.total_tokens if trace else None,
        latency_ms=trace.total_latency_ms if trace else 0.0,
        trace=trace,
    )
