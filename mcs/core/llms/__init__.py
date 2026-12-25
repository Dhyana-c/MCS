"""Shared LLM backends, trace models, and budget-guarded chat entry point."""

from mcs.core.llms.anthropic import AnthropicAgentLLM
from mcs.core.llms.base import (
    AgentLLMInterface,
    AssistantMessage,
    LLMCallTrace,
    MessageSummary,
    OutputTruncated,
    TokenUsage,
    bounded_chat,
)
from mcs.core.llms.callable import CallableAgentLLM
from mcs.core.llms.openai import OpenAIAgentLLM
from mcs.core.llms.registry import (
    AGENT_LLM_REGISTRY,
    DEFAULT_BASE_URLS,
    PROVIDER_TO_MCS_LLM,
    build_llm,
)

__all__ = [
    "AgentLLMInterface",
    "AssistantMessage",
    "CallableAgentLLM",
    "OpenAIAgentLLM",
    "AnthropicAgentLLM",
    "TokenUsage",
    "MessageSummary",
    "LLMCallTrace",
    "OutputTruncated",
    "bounded_chat",
    "DEFAULT_BASE_URLS",
    "AGENT_LLM_REGISTRY",
    "PROVIDER_TO_MCS_LLM",
    "build_llm",
]
