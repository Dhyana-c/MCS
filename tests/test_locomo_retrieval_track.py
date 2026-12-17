"""LoCoMo 检索副轨采集测试（不调真实 LLM）。

覆盖 ``LoCoMoCapturingMemory`` 对 timeline / read_source 的触达捕获（golden_cage
基类只捕 search / associate），以及「捕获 → session 序列 → 报告副表」这条链路。
"""

from __future__ import annotations

import json

from bench.locomo.metrics import retrieved_sessions
from bench.locomo.scripts.agent_eval import LoCoMoCapturingMemory
from bench.locomo.scripts.analyze import write_report
from mcs.entities.graph import CLASS_EVENT, Node

# ---------- fakes ----------


class _Store:
    def __init__(self, nodes: dict[str, Node]):
        self.nodes = nodes

    def get_node(self, nid: str):
        return self.nodes.get(nid)

    def get_nodes(self, nids: list[str]):
        return [self.nodes[n] for n in nids if n in self.nodes]


class _Budget:
    """estimate = 字符数（口径与真实 tokenizer 无关，只为触发 T 截断分支）。"""

    def __init__(self, T: int):
        self.T = T

    def estimate(self, text: str) -> int:
        return len(text)


class _QueryEngine:
    def __init__(self, events: list[Node], T: int):
        self.events = events
        self.token_budget = _Budget(T)

    def narrative_timeline(self, universe: str, limit=None):
        evs = [e for e in self.events if e.universe == universe]
        return evs[:limit] if limit else evs


class _MCS:
    def __init__(self, nodes: dict[str, Node], events: list[Node], T: int = 10_000):
        self.store = _Store(nodes)
        self.query_engine = _QueryEngine(events, T)

    def shutdown(self):
        pass


def _event(nid: str, ts: str, universe: str, sessions: list[str] = ()) -> Node:
    ext = {"event_meta": {"timestamp": ts}}
    if sessions:
        ext["source_tracking"] = {
            "sources": [{"doc_id": "conv-26", "chunk_id": c} for c in sessions]
        }
    return Node(id=nid, name=f"事件{nid}", content=f"内容{nid}",
                node_class=CLASS_EVENT, universe=universe, extensions=ext)


def _memory(nodes: list[Node], events: list[Node], T: int = 10_000):
    node_map = {n.id: n for n in list(nodes) + list(events)}
    return LoCoMoCapturingMemory(lambda: _MCS(node_map, events, T))


# ---------- timeline 捕获 ----------


def test_timeline_captures_rendered_nodes():
    events = [_event(f"ev{i}", f"2023-05-0{i}T10:00:00", "conv-26") for i in (1, 2, 3)]
    mem = _memory([], events)
    try:
        text = mem._do_timeline("conv-26", 0)
        rec = mem.records[-1]
        assert rec["tool"] == "timeline"
        assert [n.id for n in rec["nodes"]] == ["ev1", "ev2", "ev3"]
        assert "[id:ev1]" in text
    finally:
        mem.shutdown()


def test_timeline_capture_respects_t_truncation():
    """边界：被 T 截掉的事件 MUST NOT 计入触达（否则 recall 虚高）。

    捕获走「已渲染文本抠 id」而非复算 narrative_timeline——首条无条件纳入，
    T 卡在只装得下首条的位置。
    """
    events = [_event(f"ev{i}", f"2023-05-0{i}T10:00:00", "conv-26") for i in (1, 2, 3)]
    mem = _memory([], events, T=45)  # 单条渲染 ~40 字符，两条必超
    try:
        text = mem._do_timeline("conv-26", 0)
        assert [n.id for n in mem.records[-1]["nodes"]] == ["ev1"]
        assert "[id:ev2]" not in text
    finally:
        mem.shutdown()


def test_timeline_empty_universe_captures_nothing():
    mem = _memory([], [_event("ev1", "2023-05-01T10:00:00", "conv-30")])
    try:
        mem._do_timeline("conv-26", 0)  # 该 universe 无事件
        assert mem.records[-1]["nodes"] == []
    finally:
        mem.shutdown()


# ---------- read_source 捕获 ----------


def test_read_source_captures_node_even_without_sources():
    """无来源记录的节点也算触达（其本身被 agent 拿在手里；retrieved_sessions 自会忽略）。"""
    n = Node(id="n1", name="事实", content="内容")
    mem = _memory([n], [])
    try:
        out = mem._do_read_source("n1")
        assert "无来源记录" in out
        assert [x.id for x in mem.records[-1]["nodes"]] == ["n1"]
    finally:
        mem.shutdown()


def test_read_source_missing_node_captures_empty():
    mem = _memory([], [])
    try:
        out = mem._do_read_source("ghost")
        assert out.startswith("[error]")
        assert mem.records[-1]["nodes"] == []
    finally:
        mem.shutdown()


# ---------- 捕获 → session 序列 ----------


def test_touched_to_sessions_dedup_keeps_touch_order():
    events = [
        _event("ev1", "2023-05-01T10:00:00", "conv-26", ["session_3"]),
        _event("ev2", "2023-05-02T10:00:00", "conv-26", ["session_1", "session_3"]),
    ]
    mem = _memory([], events)
    try:
        mem._do_timeline("conv-26", 0)
        assert retrieved_sessions(mem.touched_nodes()) == [3, 1]
    finally:
        mem.shutdown()


def test_reset_isolates_per_question_records():
    """池化借还的关键边界：reset() 后上一题触达 MUST NOT 串进本题。"""
    events = [_event("ev1", "2023-05-01T10:00:00", "conv-26", ["session_5"])]
    mem = _memory([], events)
    try:
        mem._do_timeline("conv-26", 0)
        assert mem.touched_nodes()
        mem.reset()
        assert mem.touched_nodes() == []
        assert retrieved_sessions(mem.touched_nodes()) == []
    finally:
        mem.shutdown()


# ---------- 报告副表 ----------


def _write_jsonl(path, rows):
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows),
                    encoding="utf-8")


def test_report_renders_retrieval_subtable(tmp_path):
    _write_jsonl(tmp_path / "qa_results_conv-26.jsonl", [
        {"qid": "q1", "category": 1, "judge_correct": True, "f1": 0.8},
        {"qid": "q2", "category": 4, "judge_correct": False, "f1": 0.1},
    ])
    _write_jsonl(tmp_path / "retrieval_results_conv-26.jsonl", [
        # q1 命中（gold 全在 top-k），q2 全未命中
        {"qid": "q1", "gold_sessions": [1, 2], "ranked_sessions": [1, 2, 7]},
        {"qid": "q2", "gold_sessions": [3], "ranked_sessions": [8, 9]},
    ])
    agg = write_report(tmp_path)

    ret = agg["retrieval"]
    assert ret["n"] == 2
    assert ret["any_hit@5"] == 0.5
    assert ret["all_hit@5"] == 0.5
    assert ret["recall@5"] == 0.5  # (2/2 + 0/1) / 2
    report = (tmp_path / "REPORT.md").read_text(encoding="utf-8")
    assert "检索轨 session 级 Recall@k" in report


def test_report_without_retrieval_rows_omits_subtable(tmp_path):
    """检索文件缺失（旧跑结果）时报告照常出，仅无检索副表。"""
    _write_jsonl(tmp_path / "qa_results_conv-26.jsonl", [
        {"qid": "q1", "category": 1, "judge_correct": True, "f1": 0.8},
    ])
    agg = write_report(tmp_path)
    assert "retrieval" not in agg
    report = (tmp_path / "REPORT.md").read_text(encoding="utf-8")
    assert "Recall@k" not in report
