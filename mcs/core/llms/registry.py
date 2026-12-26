"""Provider defaults, adapter registry, and unified LLM factory."""

from __future__ import annotations

from mcs.core.llms.anthropic import AnthropicAgentLLM
from mcs.core.llms.base import AgentLLMInterface
from mcs.core.llms.openai import OpenAIAgentLLM

DEFAULT_BASE_URLS: dict[str, str] = {
    "deepseek": "https://api.deepseek.com",
    "ollama": "http://localhost:11434/v1",
    "claude": "https://api.anthropic.com",
    "openai": "https://api.openai.com/v1",
}

# Built-in providers supported by both MCSConfig and the native adapter layer.
AGENT_LLM_REGISTRY: dict[str, type[AgentLLMInterface]] = {
    "deepseek": OpenAIAgentLLM,
    "ollama": OpenAIAgentLLM,
    "claude": AnthropicAgentLLM,
}

# Kept for callers mapping provider keys to legacy MCSConfig short names.
PROVIDER_TO_MCS_LLM: dict[str, str] = {
    "deepseek": "deepseek",
    "ollama": "ollama",
    "claude": "claude",
}


def build_llm(
    provider: str,
    model: str,
    *,
    api_key: str = "",
    base_url: str | None = None,
    auth_token: str | None = None,
    thinking: str | None = None,
    timeout: float | None = None,
) -> AgentLLMInterface:
    """Instantiate a built-in LLM backend shared by ``Graph``, CLI, and ``mcs_agent``."""
    if provider not in AGENT_LLM_REGISTRY and provider != "openai":
        raise ValueError(
            f"未知 LLM provider: {provider!r}；可用: {sorted([*AGENT_LLM_REGISTRY, 'openai'])}"
        )
    if thinking and provider == "claude":
        raise ValueError("thinking requires a built-in OpenAI-compatible adapter")
    endpoint = base_url or DEFAULT_BASE_URLS.get(provider)
    adapter = AGENT_LLM_REGISTRY.get(provider, OpenAIAgentLLM)
    if provider == "claude":
        return adapter(
            model,
            api_key=api_key,
            base_url=endpoint,
            auth_token=auth_token,
            timeout=timeout,
        )
    return adapter(
        model,
        api_key=api_key or ("local" if provider == "ollama" else ""),
        base_url=endpoint,
        auth_token=auth_token,
        timeout=timeout,
        **({"thinking": thinking} if thinking else {}),
    )
