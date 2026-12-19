"""Legacy MCS facade backed exclusively by the native :class:`Graph`."""

from __future__ import annotations

from typing import Any

from mcs.core.contracts import WriteContext
from mcs.core.graph import Graph
from mcs.entities.decisions import IngestInput
from mcs.stores.graph_store import REALITY


class MCS:
    """Keep the established facade while delegating all behavior to one Graph."""

    def __init__(self, graph: Graph):
        self._graph = graph
        # The native store is intentionally exposed for diagnostics and migration.
        self.store = graph.store

    @property
    def graph(self) -> Graph:
        return self._graph

    def __getattr__(self, name: str) -> Any:
        # Native query, evidence, revision and lifecycle methods remain available
        # through the old aggregate without maintaining forwarding duplicates.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._graph, name)

    def ingest(self, data: str | IngestInput, **metadata: Any) -> Any:
        """Return a WriteContext-shaped result containing a native CommitResult.

        No legacy Node objects are manufactured. Native source/entity/fact/event
        identifiers live in ``ctx.native_result`` and ``metadata['native_result']``.
        """
        from mcs.core.provenance import manifest

        if isinstance(data, str):
            data = IngestInput(content=data)
        if not isinstance(data, IngestInput):
            raise TypeError("ingest expects text or IngestInput")
        merged = {**data.metadata, **metadata}
        universe = data.work_id or REALITY
        doc = merged.get("doc_id", merged.get("doc"))
        chunk = str(merged.get("chunk_id", merged.get("chunk", "0")))
        version = merged.get("version")
        kwargs = {"doc": doc, "chunk": chunk}
        if version is not None:
            original, versioned_doc = manifest(
                self._graph.store, data.content, doc, universe, version, [data.content]
            )
            kwargs.update(doc=versioned_doc, location=(original, 0))

        endorsements = []
        if data.source is not None:
            if data.source.target_ids:
                raise NotImplementedError(
                    "Legacy source endorsement targets have no native equivalent; "
                    "ingest evidence-backed facts instead"
                )
            chunks = data.source.chunks or [{"content": data.source.name}]
            for index, item in enumerate(chunks):
                content = item.get("content", "")
                if not content.strip():
                    continue
                endorsements.append(
                    {
                        "content": content,
                        "doc": data.source.name,
                        "chunk": str(item.get("chunk_id", index)),
                    }
                )

        result = self._graph.commit_structured(
            data.content,
            timestamp=data.timestamp,
            work_id=data.work_id,
            event_name=data.event_name,
            endorsements=endorsements,
            **kwargs,
        )
        context = WriteContext(
            user_input=data.content,
            processed=data.content,
            persisted=True,
            metadata=merged,
            target_universe=universe,
        )
        context.native_result = result
        context.metadata["native_result"] = result
        context.metadata["source_ids"] = result.raw_result.get("endorsement_sources", [])
        return context

    def run_compaction(self, changed_nodes: list[Any]) -> dict:
        """Apply native bounded maintenance to changed native IDs or legacy shapes."""
        centers = {getattr(node, "id", node) for node in changed_nodes}
        return self._graph.maintain(apply=True, centers=centers)

    def run_maintenance(self, force: bool = False) -> dict:
        """Dry-run by default; ``force=True`` explicitly authorizes paid review."""
        return self._graph.maintain(apply=force)

    @staticmethod
    def _plugin_removed(*args, **kwargs):
        raise NotImplementedError(
            "Legacy runtime plugins were removed from the single Graph core. "
            "Use native Graph configuration or a source-backed revision proposal."
        )

    register_plugin = _plugin_removed
    register_shared_plugin = _plugin_removed
    unregister_plugin = _plugin_removed
    get_plugin = _plugin_removed

    @property
    def write_pipeline(self):
        self._plugin_removed()

    @property
    def query_engine(self):
        self._plugin_removed()

    @property
    def write_manager(self):
        self._plugin_removed()

    @property
    def read_manager(self):
        self._plugin_removed()

    def show(self) -> str:
        return """## Native Graph
```mermaid
flowchart TD
    A[原文与结构化输入] --> B[Writer 校验与原子提交]
    B --> C[实体 / 事实 / 事件 / 来源]
    C --> D[search / associate / timeline / read_source]
    C --> E[propose / maintain / revisions]
```
"""

    def shutdown(self) -> None:
        self._graph.shutdown()
