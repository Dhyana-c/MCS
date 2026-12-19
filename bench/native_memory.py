"""Benchmark-only observation helpers for the native Graph public API."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mcs.entities.decisions import IngestInput
from mcs.rendering import format_ingest_status

_ID = re.compile(r"\[id:([^\]\s]+)\]")


@dataclass(frozen=True)
class ObservedRecord:
    """A native ID plus its immutable source coordinates for offline metrics."""

    id: str
    name: str
    content: str
    universe: str
    extensions: dict[str, Any] = field(default_factory=dict)


class NativeMemory:
    """Small benchmark facade; production code continues to use Graph directly."""

    def __init__(self, build_fn: Callable[[], Any]) -> None:
        self._mcs = build_fn()
        self._graph = getattr(self._mcs, "graph", self._mcs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._mcs, name)

    def learn(self, text: str, work_id: str | None = None) -> str:
        if hasattr(self._mcs, "ingest"):
            result = self._mcs.ingest(IngestInput(content=text, work_id=work_id))
            return format_ingest_status(result)
        result = self._graph.commit_structured(text, work_id=work_id)
        return format_ingest_status(type("Result", (), {"native_result": result, "persisted": True})())

    def shutdown(self) -> None:
        self._mcs.shutdown()

    @staticmethod
    def ids(text: str) -> list[str]:
        return list(dict.fromkeys(_ID.findall(text)))

    def observations(self, ids: list[str]) -> list[ObservedRecord]:
        """Resolve actual records and evidence, never IDs quoted by document content."""
        records: list[ObservedRecord] = []
        for key in ids:
            try:
                key = self._graph.resolve_id(key)
                if key.startswith("S"):
                    row = self._graph.store.rows(
                        "SELECT id,universe,doc,body FROM documents WHERE id=?", key
                    )[0]
                    name, content, universe = row[2], row[3], row[1]
                elif key.startswith("T"):
                    row = self._graph.store.rows(
                        "SELECT id,universe,anchor,content FROM active_events WHERE id=?", key
                    )[0]
                    name, content, universe = row[2], row[3], row[1]
                else:
                    row = self._graph.store.node(key)
                    name, content, universe = row["name"], row["content"], row["universe"]
                sources = [
                    {"doc_id": item["document"], "chunk_id": item["chunk"], "source": item["source"]}
                    for item in self._graph.evidence(key, limit=100)
                ]
            except (IndexError, KeyError, ValueError):
                continue
            records.append(
                ObservedRecord(
                    id=key,
                    name=name or key,
                    content=content,
                    universe=universe,
                    extensions={"source_tracking": {"sources": sources}},
                )
            )
        return records

    def capture(self, text: str) -> list[ObservedRecord]:
        return self.observations(self.ids(text))
