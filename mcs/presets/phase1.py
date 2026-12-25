"""Compatibility builders for the single native :class:`mcs.core.graph.Graph`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcs.core.mcs import MCS
    from mcs.entities.config import MCSConfig


@dataclass(frozen=True)
class NativeCapability:
    """Introspection metadata replacing instantiable legacy plugin classes."""

    operation: str
    description: str


_CAPABILITIES = {
    "source_tracking": NativeCapability("evidence/read_source", "原文、证据跨度与来源回溯"),
    "summary": NativeCapability("graph_summary", "确定性图摘要"),
    "idempotency_check": NativeCapability("Writer.ingest", "原文哈希幂等"),
    "fanout_reducer": NativeCapability("maintain/compact", "有界扇出审查与方向压缩"),
    "summary_regen": NativeCapability("revisions", "经证据复核的修订"),
    "graph_summary": NativeCapability("graph_summary", "确定性图摘要"),
    "alias_index": NativeCapability("Index", "别名与向量候选"),
    "alias_entry": NativeCapability("search", "关键词、向量及混合检索"),
    "hub_fallback": NativeCapability("search/associate", "有界候选与邻域探索"),
    "priority_trim": NativeCapability("associate", "字节预算内邻域视图"),
    "semantic_trim": NativeCapability("Index.order_neighbors", "语义邻域排序"),
    "deepseek_llm": NativeCapability("Writer", "OpenAI 兼容模型后端"),
    "claude_llm": NativeCapability("Writer", "Anthropic 模型后端"),
    "ollama_llm": NativeCapability("Writer", "本地 OpenAI 兼容模型后端"),
}


def get_phase1_plugin_registry() -> dict[str, NativeCapability]:
    """Return native capability descriptions; no runtime plugin is instantiated."""
    return dict(_CAPABILITIES)


class Phase1Builder:
    """Keep the established builder name while constructing only ``MCS(Graph)``."""

    def __init__(
        self,
        config: MCSConfig,
        *,
        budget=None,
        embedding=None,
        view_bytes: int | None = None,
        auto_split: bool = False,
        auto_revise: bool = False,
        trace_path: str | None = None,
    ):
        self.config = config
        self.budget = budget
        self.embedding = embedding
        self.view_bytes = view_bytes
        self.auto_split = auto_split
        self.auto_revise = auto_revise
        self.trace_path = trace_path

    def get_plugin_class(self, name: str) -> NativeCapability | None:
        """Deprecated introspection helper; custom plugin loading is not supported."""
        if ":" in name:
            raise NotImplementedError(
                "Legacy import-path plugins were removed; configure the native Graph instead"
            )
        return _CAPABILITIES.get(name)

    def build(self) -> MCS:
        from mcs.core.builder import MCSBuilder

        return MCSBuilder(
            self.config,
            budget=self.budget,
            embedding=self.embedding,
            view_bytes=self.view_bytes,
            auto_split=self.auto_split,
            auto_revise=self.auto_revise,
            trace_path=self.trace_path,
        ).build()


def create_mcs(
    write_llm: str = "deepseek",
    read_llm: str | None = None,
    llm: str | None = None,
    db_path: str = "mcs.db",
    token_budget: int | None = None,
    max_rounds: int = 5,
    max_accumulated_nodes: int = 1000,
    plugin_configs: dict | None = None,
    budget=None,
    **kwargs,
) -> MCS:
    """Create the compatibility facade backed by one native Graph."""
    from mcs.entities.config import MCSConfig

    if llm is not None:
        write_llm = llm
        read_llm = llm
    config = MCSConfig.knowledge_graph(write_llm=write_llm, read_llm=read_llm)
    if token_budget is not None:
        config.token_budget = token_budget
    config.max_rounds = max_rounds
    config.max_accumulated_nodes = max_accumulated_nodes
    config.plugin_configs.setdefault("sqlite_storage", {})["path"] = db_path
    for name, values in (plugin_configs or {}).items():
        config.plugin_configs.setdefault(name, {}).update(values)
    # Preserve the old factory's rejection of unknown keyword configuration rather
    # than silently dropping it during the Graph translation.
    for name, value in kwargs.items():
        if not hasattr(config, name):
            raise TypeError(f"Unknown MCS configuration: {name}")
        setattr(config, name, value)
    return Phase1Builder(config, budget=budget).build()
