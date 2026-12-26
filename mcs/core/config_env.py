"""Unified environment and ``.env`` configuration resolution shared across entry points.

Supports the minimal ``MCS_*`` variable set while staying backward compatible with
legacy ``AGENT_LLM_*``, ``DEEPSEEK_*``, ``ANTHROPIC_*``, and ``MCS_LLM_*`` names.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from mcs.core.llms import AGENT_LLM_REGISTRY, DEFAULT_BASE_URLS

DEFAULT_MODELS: dict[str, str] = {
    "deepseek": "deepseek-v4-flash",
    "openai": "gpt-4o-mini",
    "claude": "claude-3-5-sonnet-latest",
    "ollama": "",
}

_TRUTHY = {"1", "true", "yes", "on"}


def load_dotenv(path: str | Path = ".env", *, override: bool = False) -> bool:
    """Load simple ``KEY=VALUE`` pairs from a ``.env`` file without extra dependencies."""
    if os.environ.get("MCS_NO_DOTENV", "").strip().lower() in _TRUTHY:
        return False
    env_path = Path(path)
    if not env_path.is_file():
        return False
    for raw_line in env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if override or key not in os.environ:
            os.environ[key] = value
    return True


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in _TRUTHY


@dataclass(frozen=True)
class UnifiedSettings:
    """Resolved runtime settings for CLI, examples, Web, and MCP entry points."""

    provider: str
    model: str
    api_key: str
    base_url: str | None
    auth_token: str | None
    db_path: str
    allow_estimate: bool
    config_path: str | None
    embedding_url: str

    @property
    def has_credentials(self) -> bool:
        if self.provider == "ollama":
            return True
        return bool(self.api_key or (self.provider == "claude" and self.auth_token))


def resolve_settings(
    *,
    default_db: str = "memory.db",
    load_env_file: bool = True,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    db_path: str | None = None,
    allow_estimate: bool | None = None,
) -> UnifiedSettings:
    """Resolve unified ``MCS_*`` settings with fallback to legacy variable names."""
    if load_env_file:
        load_dotenv()

    selected_provider = (
        (
            provider
            or os.environ.get("MCS_PROVIDER")
            or os.environ.get("AGENT_LLM_PROVIDER")
            or os.environ.get("MCS_LLM_PROVIDER")
            or "deepseek"
        )
        .strip()
        .lower()
    )

    selected_model = (
        model
        or os.environ.get("MCS_MODEL")
        or os.environ.get("AGENT_LLM_MODEL")
        or (os.environ.get("DEEPSEEK_MODEL") if selected_provider == "deepseek" else None)
        or (os.environ.get("ANTHROPIC_MODEL") if selected_provider == "claude" else None)
        or DEFAULT_MODELS.get(selected_provider, "")
    ).strip()

    auth_token = os.environ.get("MCS_AUTH_TOKEN") or None
    if selected_provider == "claude" and not auth_token:
        auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN") or None

    api_key = (
        os.environ.get("MCS_API_KEY")
        or os.environ.get("AGENT_LLM_API_KEY")
        or (os.environ.get("DEEPSEEK_API_KEY") if selected_provider == "deepseek" else "")
        or (os.environ.get("OPENAI_API_KEY") if selected_provider == "openai" else "")
        or (os.environ.get("ANTHROPIC_API_KEY") if selected_provider == "claude" else "")
        or ""
    ).strip()

    resolved_base_url = (
        base_url
        or os.environ.get("MCS_BASE_URL")
        or os.environ.get("AGENT_LLM_BASE_URL")
        or (os.environ.get("DEEPSEEK_BASE_URL") if selected_provider == "deepseek" else None)
        or (os.environ.get("ANTHROPIC_BASE_URL") if selected_provider == "claude" else None)
        or DEFAULT_BASE_URLS.get(selected_provider)
    )

    resolved_db = db_path or os.environ.get("MCS_DB") or default_db

    resolved_allow_estimate = (
        env_bool("MCS_ALLOW_ESTIMATE") if allow_estimate is None else allow_estimate
    )

    embedding_url = os.environ.get("MCS_EMBEDDING_URL") or "http://127.0.0.1:11345/v1/embeddings"

    return UnifiedSettings(
        provider=selected_provider,
        model=selected_model,
        api_key=api_key,
        base_url=resolved_base_url,
        auth_token=auth_token,
        db_path=resolved_db,
        allow_estimate=resolved_allow_estimate,
        config_path=os.environ.get("MCS_CONFIG") or None,
        embedding_url=embedding_url,
    )


def supported_providers() -> list[str]:
    return sorted({*AGENT_LLM_REGISTRY, "openai"})
