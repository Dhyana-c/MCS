"""Compatibility re-export for ``mcs.core.llms.anthropic``."""

from mcs.core.llms.anthropic import (
    AnthropicAgentLLM,
    anthropic_to_openai,
    openai_to_anthropic,
    openai_tools_to_anthropic,
)

__all__ = [
    "AnthropicAgentLLM",
    "anthropic_to_openai",
    "openai_to_anthropic",
    "openai_tools_to_anthropic",
]
