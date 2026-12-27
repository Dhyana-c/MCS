from types import SimpleNamespace

import pytest

from bench.multihop_rag.official_probe import cached_answers, question_set, run_lock
from mcs.core.checkpoint import write


def questions():
    return [
        SimpleNamespace(
            query_id=str(i), query=f"question {i}", question_type=kind, evidence_list=[]
        )
        for i, kind in enumerate(("temporal_query", "null_query", "inference_query"))
    ]


def test_all_includes_null_and_historical_questions():
    qs = questions()
    selected = question_set(qs, ["0"], count=1, seed=3, all_questions=True)
    assert len(selected) == len(qs)
    assert set(q.query_id for q in selected) == {"0", "1", "2"}
    assert selected == question_set(qs, ["0"], count=1, seed=3, all_questions=True)
    assert question_set(qs, ["0"], count=1, seed=3, all_questions=False) == [qs[2]]


def test_resume_keeps_only_completed_answers(tmp_path):
    qs = questions()
    q = qs[0]
    row = dict(
        id=q.query_id,
        query=q.query,
        question_type=q.question_type,
        gold_list=[],
        retrieval_list=[],
        full_chunks=[],
        graph_source_blocks=[],
    )
    write(tmp_path / "0.json", row)
    (tmp_path / "1.tmp").write_text("incomplete", encoding="utf8")
    assert cached_answers(tmp_path, qs) == {"0": row}
    write(tmp_path / "0.json", dict(row, query="different question"))
    with pytest.raises(ValueError):
        cached_answers(tmp_path, qs)


def test_run_lock_excludes_concurrent_workers(tmp_path):
    with run_lock(tmp_path):
        with pytest.raises(OSError), run_lock(tmp_path):
            pytest.fail("Duplicate worker acquired run lock")
    with run_lock(tmp_path):
        pass


def test_retrieval_lists_preserves_document_pages_and_upgrades_contained_spans():
    from bench.multihop_rag.official_probe import retrieval_lists
    from mcs.core import provenance
    from mcs.core.graph import Graph

    graph = Graph(":memory:")
    graph.writer.ask = lambda *_: {"entities": [], "facts": [], "events": []}
    try:
        full_doc = ("A" * 1800) + "\n" + ("B" * 1800) + "\n" + ("C" * 1800)
        graph.ingest_document(full_doc, "https://example.com/long", chunk_chars=2000)
        sid = graph.store.rows(
            "SELECT id FROM documents WHERE doc=? ORDER BY CAST(chunk AS INTEGER), chunk LIMIT 1",
            "https://example.com/long",
        )[0][0]
        orig_row = graph.store.rows(
            "SELECT original FROM source_locations WHERE source=?", sid
        )[0][0]
        sibs = graph.store.rows(
            "SELECT d.id, d.doc, d.chunk, d.body, l.pos FROM source_locations l "
            "JOIN documents d ON d.id=l.source WHERE l.original=? ORDER BY l.pos",
            orig_row,
        )
        assert len(sibs) >= 2
        doc_row = graph.store.rows("SELECT name, version FROM originals WHERE id=?", orig_row)[0]

        obs = {}
        # First read narrow span inside [0, 4000], then full [0, 4000], then page 2 [4000, end].
        with provenance.capture() as o1:
            provenance.record_span(
                sid, doc_row[0], sibs[0][2], "document", 0, full_doc[:100], 0, doc_row[1]
            )
        obs["R1"] = {"tool": "read_source", "spans": o1.spans}
        with provenance.capture() as o2:
            provenance.record_span(
                sid, doc_row[0], sibs[0][2], "document", 0, full_doc[:4000], 0, doc_row[1]
            )
        obs["R2"] = {"tool": "read_source", "spans": o2.spans}
        with provenance.capture() as o3:
            provenance.record_span(
                sid, doc_row[0], sibs[0][2], "document", 4000, full_doc[4000:], 0, doc_row[1]
            )
        obs["R3"] = {"tool": "read_source", "spans": o3.spans}

        excerpts, chunks = retrieval_lists(graph, SimpleNamespace(observations=obs))
        assert len(excerpts) == 2
        assert len(excerpts[0]["text"]) == 4000
        assert excerpts[1]["text"] == full_doc[4000:]
        assert {c["source"] for c in chunks} == {s[0] for s in sibs}
        tail_words = " ".join(full_doc[4000:].split()[:6])
        ranked_ex, ranked_ch = retrieval_lists(
            graph, SimpleNamespace(observations=obs), query=tail_words
        )
        assert ranked_ex[0]["text"] == full_doc[4000:]
        assert len(ranked_ch) == len(chunks)
    finally:
        graph.shutdown()
