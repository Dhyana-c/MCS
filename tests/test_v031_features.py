"""Unit tests for default-on v0.3.1 improvements: wide final review, ordering, BM25, guards."""

from __future__ import annotations

import json

from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs_agent.answerer import AnswerInput
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState, Record, fit_final_payload, projections


def test_wide_final_review_is_scoped_to_finalizing():
    state = QueryState(
        attention=Attention("Summarize everything across all sessions"), guidance=False
    )
    for i in range(14):
        ref = f"R{i + 1}"
        text = f"[id:S{i}] doc_{i} passage number {i} " + ("detail " * 80)
        state.records[ref] = Record(focus="main", label=f"read_source S{i}", text=text)
        state.cache[f"S{i}"] = ref
        state.recent.append(ref)
        state.attention.sources.add(ref)
    budget = RequestBudget(window=80000, strict=False, output=16384)

    state.prepare_review(final=False)
    assert len(state.reviewing) == 4
    assert next(projections(state, [], budget))[0] == 18000

    state.prepare_review(final=True)
    assert len(state.reviewing) >= 8
    cap_on = next(projections(state, [], budget))[0]
    assert cap_on == 48000
    obj_on = json.loads(state.project(cap_on, state.ranked_refs()))
    assert len(obj_on["observations"]) == 14


def test_final_order_and_fit_final_payload_keep_endpoints():
    state = QueryState(attention=Attention("Order all events across sessions"), guidance=False)
    for ref, date_s, seq in [
        ("R1", "2024-05-15", 10),
        ("R2", "2024-01-10", 1),
        ("R3", "2024-03-01", 5),
    ]:
        state.records[ref] = Record(
            focus="main",
            label=f"read_source S{seq}",
            text=f"[id:S{seq}] event {date_s} " + ("x" * 200),
        )
        state.recent.append(ref)
        state.attention.sources.add(ref)
        state.attention.source_frames[ref] = {"time_value": date_s, "time_mode": "exact"}
        state.attention.source_docs_map[ref] = seq

    state.prepare_review(final=True)
    obj = json.loads(state.project(18000, state.ranked_refs()))
    assert [it["ref"] for it in obj["observations"]] == ["R2", "R3", "R1"]
    assert "ordering_note" in obj

    # Verify ordering_note is omitted when no observation has frame time or doc_seq.
    plain = QueryState(attention=Attention("Compare two items"), guidance=False)
    for ref, s_id in [("R1", "S1"), ("R2", "S2")]:
        plain.records[ref] = Record(focus="main", label=f"read_source {s_id}", text=f"[id:{s_id}] text")
        plain.recent.append(ref)
        plain.attention.sources.add(ref)
    plain.prepare_review(final=True)
    plain_obj = json.loads(plain.project(18000, plain.ranked_refs()))
    assert "ordering_note" not in plain_obj

    # Verify fit_final_payload drops non-reviewed long item first, preserving reviewed endpoints.
    ctx = {
        "review_originals": ["R2", "R1"],
        "observations": [
            {"ref": "R2", "text": "earliest"},
            {"ref": "R9", "text": "noise " * 1200},
            {"ref": "R1", "text": "latest"},
        ],
    }
    payload = AnswerInput(
        question="order", context=json.dumps(ctx), preferences=(), termination="finalized"
    )
    fitted, _, trimmed = fit_final_payload(
        payload, RequestBudget(window=6000, strict=False, output=500)
    )
    assert trimmed is True
    kept = [it["ref"] for it in json.loads(fitted.context)["observations"]]
    assert kept == ["R2", "R1"]


def test_bm25_default_search_prefers_rare_term_cjk_and_no_banner(tmp_path):
    g = Graph(str(tmp_path / "bm25.db"))
    try:
        g.store.db.executemany(
            "INSERT INTO documents(id,universe,doc,chunk,hash,body) VALUES(?,?,?,?,?,?)",
            [
                (
                    "S1",
                    "__reality__",
                    "d1",
                    "0",
                    "h1",
                    "project project project update " + ("notes " * 80),
                ),
                ("S2", "__reality__", "d2", "0", "h2", "project kerberos migration completed"),
                ("S3", "__reality__", "d3", "0", "h3", "数据库连接迁移已完成"),
            ],
        )
        g.store.db.commit()
        out = g.search("project kerberos", mode="hybrid", kind="chunk", limit=5)
        assert "partial index unavailable" not in out
        lines = [ln for ln in out.splitlines() if ln.startswith("[id:")]
        assert lines[0].startswith("[id:S2]")
        cjk = g.search("数据库迁移", mode="keyword", kind="chunk", limit=5)
        assert "[id:S3]" in cjk
    finally:
        g.shutdown()


def test_search_skips_stale_event_row(tmp_path, monkeypatch):
    g = Graph(str(tmp_path / "stale.db"))
    try:
        monkeypatch.setattr(g.index, "encoder", object())
        monkeypatch.setattr(
            g.index, "candidates", lambda *a, **kw: [[("T_MISSING", 0.99)]]
        )
        out = g.search("anything", mode="hybrid", kind="event", limit=5)
        assert "(none)" in out
    finally:
        g.shutdown()


def test_restore_tool_schema_includes_group():
    from mcs_agent.graph_tools import RESTORE_TOOL_SCHEMA

    props = RESTORE_TOOL_SCHEMA["function"]["parameters"]["properties"]
    assert "group" in props
