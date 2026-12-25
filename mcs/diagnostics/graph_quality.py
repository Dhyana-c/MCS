"""Read-only structural and evidence diagnostics for the native Graph schema."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TextIO


@dataclass
class GraphQualityReport:
    """Structural connectivity metrics for native entity/fact nodes and adjacency."""

    node_count: int
    edge_count: int
    avg_degree: float
    isolated_node_count: int
    isolated_node_rate: float
    connected_component_count: int
    largest_component_size: int
    largest_component_ratio: float
    cross_doc_edge_count: int
    cross_doc_edge_rate: float
    node_role_distribution: dict[str, int]

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def print_summary(self, file: TextIO | None = None) -> None:
        print("=" * 60, file=file)
        print("Graph Quality Diagnostic Report", file=file)
        print("=" * 60, file=file)
        print(f"Nodes: {self.node_count:,}", file=file)
        print(f"Edges: {self.edge_count:,}", file=file)
        print(f"Average Degree: {self.avg_degree:.2f}", file=file)
        print(file=file)
        print("Connectivity:", file=file)
        print(
            f"  Isolated Nodes: {self.isolated_node_count:,} "
            f"({self.isolated_node_rate:.1%})",
            file=file,
        )
        print(f"  Connected Components: {self.connected_component_count:,}", file=file)
        print(
            f"  Largest Component: {self.largest_component_size:,} nodes "
            f"({self.largest_component_ratio:.1%})",
            file=file,
        )
        print(file=file)
        print("Cross-Document Connectivity:", file=file)
        print(f"  Cross-Doc Edges: {self.cross_doc_edge_count:,}", file=file)
        print(f"  Cross-Doc Edge Rate: {self.cross_doc_edge_rate:.1%}", file=file)
        print(file=file)
        print("Node Roles:", file=file)
        for role, count in sorted(self.node_role_distribution.items()):
            pct = count / self.node_count if self.node_count else 0
            print(f"  {role}: {count:,} ({pct:.1%})", file=file)
        print("=" * 60, file=file)


def _components(node_ids: set[str], neighbors: dict[str, set[str]]) -> list[set[str]]:
    visited = set()
    components = []
    for seed in sorted(node_ids):
        if seed in visited:
            continue
        component = {seed}
        visited.add(seed)
        queue = deque([seed])
        while queue:
            current = queue.popleft()
            for other in neighbors[current]:
                if other in node_ids and other not in visited:
                    visited.add(other)
                    component.add(other)
                    queue.append(other)
        components.append(component)
    return components


def diagnose_graph(store) -> GraphQualityReport:
    """Analyze a native ``Store`` or an object exposing its ``rows`` method."""
    nodes = store.rows("SELECT id,kind FROM nodes")
    edges = store.rows("SELECT src,dst FROM adjacency")
    node_ids = {row["id"] for row in nodes}
    neighbors = defaultdict(set)
    node_docs = defaultdict(set)
    for row in store.rows(
        """SELECT e.obj,d.doc FROM evidence e JOIN documents d ON d.id=e.source
        WHERE e.obj IN (SELECT id FROM nodes)"""
    ):
        node_docs[row["obj"]].add(row["doc"])
    cross_doc_edges = 0
    for row in edges:
        src, dst = row["src"], row["dst"]
        neighbors[src].add(dst)
        neighbors[dst].add(src)
        if node_docs[src] and node_docs[dst] and node_docs[src].isdisjoint(node_docs[dst]):
            cross_doc_edges += 1
    components = _components(node_ids, neighbors)
    degrees = Counter(key for row in edges for key in (row["src"], row["dst"]))
    isolated = sum(degrees[key] == 0 for key in node_ids)
    node_count = len(nodes)
    edge_count = len(edges)
    roles = Counter(row["kind"] for row in nodes)
    return GraphQualityReport(
        node_count=node_count,
        edge_count=edge_count,
        avg_degree=2 * edge_count / node_count if node_count else 0.0,
        isolated_node_count=isolated,
        isolated_node_rate=isolated / node_count if node_count else 0.0,
        connected_component_count=len(components),
        largest_component_size=max((len(c) for c in components), default=0),
        largest_component_ratio=max((len(c) for c in components), default=0) / node_count
        if node_count
        else 0.0,
        cross_doc_edge_count=cross_doc_edges,
        cross_doc_edge_rate=cross_doc_edges / edge_count if edge_count else 0.0,
        node_role_distribution=dict(roles),
    )


class _ReadOnlyStore:
    def __init__(self, path: str):
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        self.db = sqlite3.connect(uri, uri=True)
        self.db.row_factory = sqlite3.Row

    def rows(self, sql, *params):
        return self.db.execute(sql, params).fetchall()

    def close(self):
        self.db.close()


def diagnose_from_db(db_path: str) -> GraphQualityReport:
    """Open a native Graph database read-only and compute diagnostics."""
    store = _ReadOnlyStore(db_path)
    try:
        return diagnose_graph(store)
    finally:
        store.close()


def compare_reports(before: GraphQualityReport, after: GraphQualityReport) -> dict:
    """Compute absolute values and deltas for two diagnostic reports."""

    def delta(key: str) -> dict:
        before_val = getattr(before, key)
        after_val = getattr(after, key)
        return {
            "before": before_val,
            "after": after_val,
            "delta": after_val - before_val,
            "delta_pct": (after_val - before_val) / before_val if before_val else 0.0,
        }

    return {
        key: delta(key)
        for key in (
            "node_count",
            "edge_count",
            "avg_degree",
            "isolated_node_count",
            "isolated_node_rate",
            "connected_component_count",
            "largest_component_size",
            "largest_component_ratio",
            "cross_doc_edge_count",
            "cross_doc_edge_rate",
        )
    }


def participant_index(db):
    """Collect semantic participants independently of visible navigation edges."""
    participants = defaultdict(set)
    for obj, entity in db.execute(
        "SELECT fact,entity FROM fact_entities UNION ALL SELECT event,obj FROM event_refs"
    ):
        participants[obj].add(entity)
    return participants


def diagnose_evidence(db, participants=None):
    """Check provenance in a Graph snapshot. Ambiguous aliases are review candidates."""
    if participants is None:
        participants = participant_index(db)
    rows = db.execute

    def count(sql):
        return rows(sql).fetchone()[0]

    entities = defaultdict(set)
    for source, entity in rows(
        "SELECT e.source,e.obj FROM evidence e JOIN nodes n ON n.id=e.obj WHERE n.kind='entity'"
    ):
        entities[source].add(entity)
    missing = Counter()
    totals = Counter()
    for source, obj, kind in rows(
        """SELECT e.source,e.obj,coalesce(n.kind,'event') FROM evidence e
        LEFT JOIN nodes n ON n.id=e.obj LEFT JOIN events t ON t.id=e.obj
        WHERE n.kind='fact' OR t.id IS NOT NULL"""
    ):
        totals[kind] += 1
        if participants[obj] - entities[source]:
            missing[kind] += 1
    return dict(
        alias_collisions=count(
            """SELECT count(*) FROM (SELECT universe,name FROM aliases
            GROUP BY universe,name HAVING count(distinct entity)>1)"""
        ),
        malformed_facts=count(
            """SELECT count(*) FROM nodes n WHERE kind='fact'
            AND (SELECT count(*) FROM fact_entities f WHERE f.fact=n.id)<1"""
        ),
        unsupported_objects=count(
            """SELECT count(*) FROM (SELECT id FROM nodes UNION ALL SELECT id FROM events) x
            WHERE NOT EXISTS (SELECT 1 FROM evidence e WHERE e.obj=x.id)"""
        ),
        pending=count("SELECT count(*) FROM pending"),
        evidence_counts=dict(totals),
        missing_participant_in_chunk={k: missing[k] for k in totals},
    )
