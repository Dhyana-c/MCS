"""MCS native knowledge graph with compatibility construction facades.

``Graph`` is the only storage, ingestion and query core. ``create_mcs``,
``Phase1Builder`` and ``MCS`` preserve the established construction and ingest
entry points without maintaining a second runtime.
"""

from __future__ import annotations

__version__ = "0.1.0"

from mcs.core.builder import MCSBuilder
from mcs.core.graph import Graph
from mcs.core.index import Embedding
from mcs.core.mcs import MCS
from mcs.core.request_budget import RequestBudget
from mcs.entities.config import MCSConfig
from mcs.presets import Phase1Builder, create_mcs, get_phase1_plugin_registry
from mcs.stores.graph_store import Cut, Store


def __getattr__(name):
    if name == "create_agent":
        from mcs_agent.builder import create_agent

        return create_agent
    raise AttributeError(name)


__all__ = [
    "Graph",
    "Embedding",
    "RequestBudget",
    "Store",
    "Cut",
    "create_agent",
    "MCS",
    "MCSConfig",
    "MCSBuilder",
    "Phase1Builder",
    "create_mcs",
    "get_phase1_plugin_registry",
]
