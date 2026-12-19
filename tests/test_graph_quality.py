"""Native Graph structural diagnostics."""

import io

import pytest

from mcs.diagnostics.graph_quality import diagnose_from_db, diagnose_graph
from mcs.stores.graph_store import Store


def create_test_graph(path=":memory:"):
    graph = Store(path)
    roles = {
        "a": "entity",
        "b": "fact",
        "c": "entity",
        "d": "fact",
        "e": "entity",
        "f": "fact",
        "g": "entity",
        "h": "entity",
    }
    docs = {"a": "doc1", "b": "doc2", "c": "doc2", "d": "doc1",
            "e": "doc3", "f": "doc3", "g": "doc2", "h": "doc3"}
    with graph.write() as db:
        for key, kind in roles.items():
            db.execute(
                "INSERT INTO nodes VALUES(?,?,?,?,?,?)",
                (key, "__reality__", kind, key.upper(), "Node " + key.upper(), key),
            )
        for i, doc in enumerate(("doc1", "doc2", "doc3"), 1):
            db.execute(
                "INSERT INTO documents(id,universe,doc,chunk,hash,body) VALUES(?,?,?,?,?,?)",
                (f"S{i}", "__reality__", doc, "0", str(i), doc),
            )
        for key, doc in docs.items():
            db.execute("INSERT INTO evidence VALUES(?,?,?,?)", (key, f"S{doc[-1]}", 0, 1))
        for fact, entity in (("b", "a"), ("b", "c"), ("b", "g"), ("f", "e"), ("f", "h")):
            db.execute("INSERT INTO fact_entities VALUES(?,?)", (fact, entity))
            db.execute("INSERT INTO adjacency VALUES(?,?)", (fact, entity))
    return graph


def test_diagnose_basic_metrics():
    graph = create_test_graph()
    try:
        report = diagnose_graph(graph)
        assert report.node_count == 8
        assert report.edge_count == 5
        assert report.avg_degree == pytest.approx(1.25)
        assert report.isolated_node_count == 1
        assert report.isolated_node_rate == pytest.approx(1 / 8)
        assert report.connected_component_count == 3
        assert report.largest_component_size == 4
        assert report.largest_component_ratio == pytest.approx(4 / 8)
        assert report.cross_doc_edge_count == 1
        assert report.cross_doc_edge_rate == pytest.approx(1 / 5)
        assert report.node_role_distribution == {"entity": 5, "fact": 3}
    finally:
        graph.close()


def test_diagnose_empty_graph():
    graph = Store(":memory:")
    try:
        report = diagnose_graph(graph)
        assert report.node_count == report.edge_count == 0
        assert report.avg_degree == report.isolated_node_rate == 0
        assert report.connected_component_count == report.largest_component_size == 0
        assert report.cross_doc_edge_rate == 0
    finally:
        graph.close()


def test_report_serialization():
    graph = create_test_graph()
    try:
        report = diagnose_graph(graph)
        assert report.to_dict()["node_count"] == 8
        assert '"node_count": 8' in report.to_json()
        output = io.StringIO()
        report.print_summary(file=output)
        assert "Nodes: 8" in output.getvalue()
        assert "Edges: 5" in output.getvalue()
    finally:
        graph.close()


def test_diagnose_from_db_is_read_only(tmp_path):
    path = tmp_path / "quality.db"
    graph = create_test_graph(path)
    graph.close()
    before = path.read_bytes()
    report = diagnose_from_db(str(path))
    assert report.node_count == 8
    assert path.read_bytes() == before
