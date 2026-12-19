"""Compatibility re-export for ``mcs.core.llms.registry``."""

from mcs.core.llms.registry import (
    AGENT_LLM_REGISTRY,
    DEFAULT_BASE_URLS,
    PROVIDER_TO_MCS_LLM,
    build_llm,
)

__all__ = [
    "AGENT_LLM_REGISTRY",
    "DEFAULT_BASE_URLS",
    "PROVIDER_TO_MCS_LLM",
    "build_llm",
]
