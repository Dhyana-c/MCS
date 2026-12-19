"""MCS native knowledge graph with compatibility construction facades.

``Graph`` is the only storage, ingestion and query core. ``create_mcs``,
``Phase1Builder`` and ``MCS`` preserve the established construction and ingest
entry points without maintaining a second runtime.

The ``mcs`` package has zero dependency on ``mcs_agent`` or ``mcs_mcp``. Use
``from mcs_agent import create_agent`` for the conversational ReAct agent.
"""

from __future__ import annotations

__version__ = "0.2.0"

from mcs.core.builder import MCSBuilder
from mcs.core.graph import Graph
from mcs.core.index import Embedding
from mcs.core.mcs import MCS
from mcs.core.request_budget import RequestBudget
from mcs.entities.config import MCSConfig
from mcs.presets import Phase1Builder, create_mcs, get_phase1_plugin_registry
from mcs.stores.graph_store import Cut, Store

__all__ = [
    "Graph",
    "Embedding",
    "RequestBudget",
    "Store",
    "Cut",
    "MCS",
    "MCSConfig",
    "MCSBuilder",
    "Phase1Builder",
    "create_mcs",
    "get_phase1_plugin_registry",
]
