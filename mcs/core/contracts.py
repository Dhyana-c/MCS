"""Stable internal results shared by the native graph and legacy facade."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class WriteContext:
    """Compatibility result shape for :meth:`mcs.core.mcs.MCS.ingest`.

    The old pipeline's fields remain inspectable, but native writes only populate
    input, persistence, metadata and ``native_result``. Empty legacy collections
    are deliberate: the facade never fabricates old Node or Decision objects.
    """

    system_prompt: str = ""
    user_input: str = ""
    processed: str = ""
    related: list[Any] = field(default_factory=list)
    concepts: list[Any] = field(default_factory=list)
    decisions: list[Any] = field(default_factory=list)
    changed: list[Any] = field(default_factory=list)
    persisted: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    event_node: Any = None
    source_nodes: list[Any] = field(default_factory=list)
    target_universe: str = "__reality__"
    work_events: list[Any] = field(default_factory=list)
    work_event_nodes: list[Any] = field(default_factory=list)
    native_result: CommitResult | list[CommitResult] | None = None


@dataclass(frozen=True)
class CommitResult:
    """The committed native identifiers, without manufacturing legacy graph nodes."""

    source_id: str
    entity_ids: dict[str, str] = field(default_factory=dict)
    fact_ids: list[str] = field(default_factory=list)
    event_ids: list[str] = field(default_factory=list)
    pending: int = 0
    duplicate: bool = False
    universe: str = "__reality__"
    structured_event_id: str | None = None
    raw_result: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_native(cls, result: dict[str, Any], universe: str) -> CommitResult:
        return cls(
            source_id=result["source"],
            entity_ids=dict(result.get("entities", {})),
            fact_ids=list(result.get("facts", [])),
            event_ids=list(result.get("events", [])),
            pending=result.get("pending", 0),
            duplicate=bool(result.get("duplicate", False)),
            universe=universe,
            structured_event_id=result.get("structured_event"),
            raw_result=result,
        )
