"""LoCoMo retrieval-track capture against real native Graph records."""

from __future__ import annotations

import hashlib
import json

from bench.locomo.metrics import retrieved_sessions
from bench.locomo.scripts.agent_eval import LoCoMoCapturingMemory
from bench.locomo.scripts.analyze import write_report
from mcs import Graph


def _memory(events=(), *, with_node=False):
    graph = Graph(":memory:")
    with graph.store.write() as db:
        grouped: dict[tuple[str, str], list[str]] = {}
        for event_id, _, universe, sessions in events:
            for session in sessions:
                grouped.setdefault((universe, session), []).append(f"内容{event_id}")
        sources = {}
        for pos, ((universe, session), contents) in enumerate(grouped.items()):
            body = "\n".join(contents)
            source = f"S{pos}"
            db.execute(
                "INSERT INTO documents(id,universe,doc,chunk,hash,body) VALUES(?,?,?,?,?,?)",
                (
                    source,
                    universe,
                    "conv-26",
                    session,
                    hashlib.sha256(body.encode()).hexdigest(),
                    body,
                ),
            )
            sources[(universe, session)] = (source, body)
        for event_id, timestamp, universe, sessions in events:
            content = f"内容{event_id}"
            db.execute(
                "INSERT INTO events(id,universe,content,clock,start,end,raw,precision,anchor) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    event_id,
                    universe,
                    content,
                    "calendar",
                    timestamp,
                    timestamp,
                    timestamp,
                    "timestamp",
                    "test",
                ),
            )
            for session in sessions:
                source, body = sources[(universe, session)]
                start = body.index(content)
                db.execute(
                    "INSERT INTO evidence VALUES(?,?,?,?)",
                    (event_id, source, start, start + len(content)),
                )
        node_id = graph.store.entity("__reality__", "无来源节点", "内容", "isolated") if with_node else None
    return LoCoMoCapturingMemory(lambda: graph), node_id


# ---------- timeline capture ----------


def test_timeline_captures_rendered_native_events():
    events = [(f"T{i}", f"2023-05-0{i}T10:00:00", "conv-26", []) for i in (1, 2, 3)]
    mem, _ = _memory(events)
    try:
        text = mem.timeline("conv-26", 0)
        rec = mem.records[-1]
        assert rec["tool"] == "timeline"
        assert [n.id for n in rec["nodes"]] == ["T1", "T2", "T3"]
        assert "[id:T1]" in text
    finally:
        mem.shutdown()


def test_timeline_capture_respects_render_limit():
    """Paged-out events must not inflate retrieval recall."""
    events = [(f"T{i}", f"2023-05-0{i}T10:00:00", "conv-26", []) for i in (1, 2, 3)]
    mem, _ = _memory(events)
    try:
        text = mem.timeline("conv-26", 2)
        assert [n.id for n in mem.records[-1]["nodes"]] == ["T1", "T2"]
        assert "[id:T3]" not in text
    finally:
        mem.shutdown()


def test_timeline_empty_universe_captures_nothing():
    mem, _ = _memory([("T1", "2023-05-01T10:00:00", "conv-30", [])])
    try:
        mem.timeline("conv-26", 0)
        assert mem.records[-1]["nodes"] == []
    finally:
        mem.shutdown()


# ---------- read_source capture ----------


def test_read_source_captures_native_node_even_without_sources():
    mem, node_id = _memory(with_node=True)
    try:
        out = mem.read_source(node_id)
        assert out == "(none)"
        assert [x.id for x in mem.records[-1]["nodes"]] == [node_id]
    finally:
        mem.shutdown()


def test_read_source_missing_node_captures_empty():
    mem, _ = _memory()
    try:
        out = mem.read_source("ghost")
        assert out == "(none)"
        assert mem.records[-1]["nodes"] == []
    finally:
        mem.shutdown()


# ---------- capture -> session sequence ----------


def test_touched_to_sessions_dedup_keeps_touch_order():
    events = [
        ("T1", "2023-05-01T10:00:00", "conv-26", ["session_3"]),
        ("T2", "2023-05-02T10:00:00", "conv-26", ["session_1", "session_3"]),
    ]
    mem, _ = _memory(events)
    try:
        mem.timeline("conv-26", 0)
        assert retrieved_sessions(mem.touched_nodes()) == [3, 1]
    finally:
        mem.shutdown()


def test_reset_isolates_per_question_records():
    mem, _ = _memory([("T1", "2023-05-01T10:00:00", "conv-26", ["session_5"])])
    try:
        mem.timeline("conv-26", 0)
        assert mem.touched_nodes()
        mem.reset()
        assert mem.touched_nodes() == []
        assert retrieved_sessions(mem.touched_nodes()) == []
    finally:
        mem.shutdown()


# ---------- report subtable ----------


def _write_jsonl(path, rows):
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8"
    )


def test_report_renders_retrieval_subtable(tmp_path):
    _write_jsonl(
        tmp_path / "qa_results_conv-26.jsonl",
        [
            {"qid": "q1", "category": 1, "judge_correct": True, "f1": 0.8},
            {"qid": "q2", "category": 4, "judge_correct": False, "f1": 0.1},
        ],
    )
    _write_jsonl(
        tmp_path / "retrieval_results_conv-26.jsonl",
        [
            {"qid": "q1", "gold_sessions": [1, 2], "ranked_sessions": [1, 2, 7]},
            {"qid": "q2", "gold_sessions": [3], "ranked_sessions": [8, 9]},
        ],
    )
    agg = write_report(tmp_path)

    ret = agg["retrieval"]
    assert ret["n"] == 2
    assert ret["any_hit@5"] == 0.5
    assert ret["all_hit@5"] == 0.5
    assert ret["recall@5"] == 0.5
    report = (tmp_path / "REPORT.md").read_text(encoding="utf-8")
    assert "检索轨 session 级 Recall@k" in report


def test_report_without_retrieval_rows_omits_subtable(tmp_path):
    _write_jsonl(
        tmp_path / "qa_results_conv-26.jsonl",
        [{"qid": "q1", "category": 1, "judge_correct": True, "f1": 0.8}],
    )
    agg = write_report(tmp_path)
    assert "retrieval" not in agg
    report = (tmp_path / "REPORT.md").read_text(encoding="utf-8")
    assert "Recall@k" not in report
