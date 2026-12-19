"""Callable adapter bridging ``(messages, tools) -> dict`` to ``AgentLLMInterface``."""

from __future__ import annotations

from collections.abc import Callable

from mcs.core.llms.base import AgentLLMInterface, AssistantMessage, LLMCallTrace


class CallableAgentLLM(AgentLLMInterface):
    """Wrap a plain callable as an ``AgentLLMInterface`` backend."""

    def __init__(self, llm_call: Callable[[list[dict], list[dict]], dict]) -> None:
        self._llm_call = llm_call

    def chat(self, messages: list[dict], tools: list[dict]) -> AssistantMessage:
        raw = self._llm_call(messages, tools)
        if not isinstance(raw, dict):
            raise TypeError(
                f"CallableAgentLLM 包的 callable 须返回 dict， got {type(raw).__name__}"
            )
        trace = raw.get("_trace")
        return AssistantMessage(
            content=raw.get("content"),
            tool_calls=list(raw.get("tool_calls") or []),
            trace=trace if isinstance(trace, LLMCallTrace) else None,
        )
