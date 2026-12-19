"""Translate the established MCS configuration into the single native Graph."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mcs.entities.config import (
    PHASE1_READ_PLUGINS,
    PHASE1_SHARED_PLUGINS,
    PHASE1_WRITE_PLUGINS,
)

if TYPE_CHECKING:
    from mcs.core.mcs import MCS
    from mcs.entities.config import MCSConfig


_DEFAULT_PLUGINS = set(PHASE1_SHARED_PLUGINS + PHASE1_WRITE_PLUGINS + PHASE1_READ_PLUGINS)
_LLM_NAMES = {"deepseek_llm", "claude_llm", "ollama_llm"}


class MCSBuilder:
    """Build an :class:`MCS` facade without instantiating the legacy plugin core."""

    def __init__(self, config: MCSConfig, *, budget=None):
        self.config = config
        self.budget = budget

    def _validate(self) -> None:
        cfg = self.config
        configured = set(cfg.shared_plugins + cfg.write_plugins + cfg.read_plugins)
        unsupported = configured - _DEFAULT_PLUGINS
        if unsupported:
            raise NotImplementedError(
                "Legacy runtime plugins cannot be mapped to Graph: " + ", ".join(sorted(unsupported))
            )
        if cfg.prompt_overrides:
            raise NotImplementedError(
                "Legacy prompt_overrides are not silently ignored; use the native Writer prompts"
            )
        if not cfg.auto_persist:
            raise NotImplementedError("Graph commits synchronously; auto_persist=False is unsupported")
        if cfg.max_rounds != 5 or cfg.max_accumulated_nodes != 1000:
            raise NotImplementedError("Legacy traversal limits have no Graph equivalent")
        if cfg.write_llm not in _LLM_NAMES:
            raise ValueError(f"Native Graph requires one of {sorted(_LLM_NAMES)} as write_llm")
        if cfg.read_llm and cfg.read_llm != cfg.write_llm:
            raise NotImplementedError("Graph uses one model backend; distinct read/write LLMs are unsupported")
        for name, values in cfg.plugin_configs.items():
            if name not in _LLM_NAMES | {"sqlite_storage"} and values:
                raise NotImplementedError(f"Legacy plugin config has no Graph equivalent: {name}")

    def _path(self) -> str:
        path = self.config.plugin_configs.get("sqlite_storage", {}).get("path") or ":memory:"
        if path != ":memory:":
            from mcs.stores.graph_store import storage_layout

            if storage_layout(path) == "plugin":
                raise ValueError(
                    "Legacy database detected. It will not be opened for writing; "
                    "run `python -m mcs migrate --source OLD --target NEW` first"
                )
        return path

    def _llm(self):
        name = self.config.write_llm
        values = self.config.plugin_configs.get(name, {})
        unknown = set(values) - {"model", "api_key", "base_url", "auth_token", "think"}
        if unknown:
            raise NotImplementedError(f"Unsupported native LLM settings: {sorted(unknown)}")
        provider = name.removesuffix("_llm")
        model = values.get("model") or ("deepseek-chat" if provider == "deepseek" else "")
        base_url = values.get("base_url")
        if provider == "deepseek":
            base_url = base_url or "https://api.deepseek.com"
        elif provider == "ollama":
            base_url = base_url or "http://localhost:11434/v1"
        if provider == "claude":
            from mcs_agent.llms import AnthropicAgentLLM

            return AnthropicAgentLLM(
                model,
                api_key=values.get("api_key", ""),
                base_url=base_url,
                auth_token=values.get("auth_token"),
            )
        from mcs_agent.llms import OpenAIAgentLLM

        thinking = None
        if provider == "ollama" and "think" in values:
            thinking = "enabled" if values["think"] else "disabled"
        return OpenAIAgentLLM(
            model,
            api_key=values.get("api_key") or ("local" if provider == "ollama" else ""),
            base_url=base_url,
            thinking=thinking,
        )

    def build(self) -> MCS:
        self._validate()
        from mcs.core.graph import Graph
        from mcs.core.mcs import MCS
        from mcs.core.request_budget import RequestBudget

        graph = Graph(
            self._path(),
            llm=self._llm(),
            budget=self.budget or RequestBudget(),
            view_bytes=max(256, int(self.config.token_budget)),
        )
        return MCS(graph)
