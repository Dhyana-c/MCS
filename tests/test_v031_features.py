"""Unit tests for default-on v0.3.1 improvements: wide final review, ordering, BM25, guards."""

from __future__ import annotations

import json

from mcs.core.graph import Graph, event_time_label
from mcs.core.request_budget import RequestBudget
from mcs_agent.answerer import AnswerInput
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState, Record, fit_final_payload, projections
from mcs_agent.graph_tools import RESTORE_TOOL_SCHEMA, build_native_tools
from mcs_agent.loop import MemoryAgent
from mcs_agent.trace import ContextEvent


def test_wide_final_review_is_opt_in_and_scoped_to_finalizing(tmp_path):
    from mcs_agent.builder import AgentConfig

    def _make_state(wide: bool) -> QueryState:
        st = QueryState(
            attention=Attention("Summarize everything across all sessions"),
            guidance=False,
            wide_final_review=wide,
        )
        for i in range(14):
            ref = f"R{i + 1}"
            text = f"[id:S{i}] doc_{i} passage number {i} " + ("detail " * 80)
            st.records[ref] = Record(focus="main", label=f"read_source S{i}", text=text)
            st.cache[f"S{i}"] = ref
            st.recent.append(ref)
            st.attention.sources.add(ref)
        return st

    budget = RequestBudget(window=80000, strict=False, output=16384)

    # Default off: stays at v0.3.0 limits (4 reviewing without guidance, 18000 cap, <=10 obs).
    default_state = _make_state(wide=False)
    assert QueryState(attention=Attention("q")).wide_final_review is False
    default_state.prepare_review(final=True)
    assert len(default_state.reviewing) == 4
    cap_off = next(projections(default_state, [], budget))[0]
    assert cap_off == 18000
    obj_off = json.loads(default_state.project(cap_off, default_state.ranked_refs()))
    assert len(obj_off["observations"]) <= 10

    # Opt-in on: wide limits apply only when final=True, not during search turns.
    state = _make_state(wide=True)
    state.prepare_review(final=False)
    assert len(state.reviewing) == 4
    assert next(projections(state, [], budget))[0] == 18000

    state.prepare_review(final=True)
    assert len(state.reviewing) >= 8
    cap_on = next(projections(state, [], budget))[0]
    assert cap_on == 48000
    obj_on = json.loads(state.project(cap_on, state.ranked_refs()))
    assert len(obj_on["observations"]) == 14

    # AgentConfig YAML parsing defaults to False and accepts explicit True.
    cfg_default = tmp_path / "default.yaml"
    cfg_default.write_text("llm:\n  provider: deepseek\n  model: m\n", encoding="utf-8")
    assert AgentConfig.from_file(str(cfg_default)).wide_final_review is False
    cfg_on = tmp_path / "on.yaml"
    cfg_on.write_text(
        "llm:\n  provider: deepseek\n  model: m\nwide_final_review: true\n", encoding="utf-8"
    )
    assert AgentConfig.from_file(str(cfg_on)).wide_final_review is True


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


def test_search_skips_stale_and_redirected_rows_before_pagination(tmp_path, monkeypatch):
    g = Graph(str(tmp_path / "stale.db"))
    try:
        g.store.db.execute(
            "INSERT INTO documents(id,universe,doc,chunk,hash,body) VALUES(?,?,?,?,?,?)",
            ("S_OK", "__reality__", "d1", "0", "h1", "valid chunk"),
        )
        g.store.db.execute(
            "INSERT INTO events(id,universe,content,clock,start,end,raw,precision,anchor) VALUES(?,?,?,?,?,?,?,?,?)",
            ("T_OLD", "__reality__", "redirected event", "calendar", None, None, "", "unknown", ""),
        )
        g.store.db.execute(
            "INSERT INTO redirects(old,current) VALUES(?,?)",
            ("T_OLD", "T_NEW"),
        )
        g.store.db.commit()
        monkeypatch.setattr(g.index, "encoder", object())
        monkeypatch.setattr(
            g.index,
            "candidates",
            lambda *a, **kw: [[("T_MISSING", 0.99), ("T_OLD", 0.95), ("S_MISSING", 0.94), ("E_MISSING", 0.93), ("S_OK", 0.5)]],
        )
        out = g.search("anything", mode="hybrid", kind="all", limit=1)
        assert "[id:S_OK]" in out
        assert "T_MISSING" not in out and "T_OLD" not in out
        assert "S_MISSING" not in out and "E_MISSING" not in out
    finally:
        g.shutdown()


def test_restore_group_controlled_by_allow_restore_group():
    base_props = RESTORE_TOOL_SCHEMA["function"]["parameters"]["properties"]
    assert "group" not in base_props
    _, schemas_off, _ = build_native_tools(include_restore=True, allow_restore_group=False)
    r_off = next(s for s in schemas_off if s["function"]["name"] == "restore")
    assert "group" not in r_off["function"]["parameters"]["properties"]
    _, schemas_on, _ = build_native_tools(include_restore=True, allow_restore_group=True)
    r_on = next(s for s in schemas_on if s["function"]["name"] == "restore")
    assert "group" in r_on["function"]["parameters"]["properties"]


def test_bm25_exact_alias_name_and_edge_cases(tmp_path):
    g = Graph(str(tmp_path / "alias.db"))
    try:
        for i in range(450):
            g.store.db.execute(
                "INSERT INTO nodes(id,universe,kind,name,content,signature) VALUES(?,?,?,?,?,?)",
                (f"E{i:04d}", "__reality__", "entity", f"Item {i}", f"mentions alpha_kw {i}", f"s{i}"),
            )
        g.store.db.execute(
            "INSERT INTO nodes(id,universe,kind,name,content,signature) VALUES(?,?,?,?,?,?)",
            ("E_ALIAS", "__reality__", "entity", "Target Alias", "unrelated summary", "sa"),
        )
        g.store.db.execute(
            "INSERT INTO aliases(universe,name,entity) VALUES(?,?,?)",
            ("__reality__", "alpha_kw", "E_ALIAS"),
        )
        g.store.db.execute(
            "INSERT INTO nodes(id,universe,kind,name,content,signature) VALUES(?,?,?,?,?,?)",
            ("E_EXACT", "__reality__", "entity", "alpha_kw", "unrelated exact", "se"),
        )
        g.store.db.execute(
            "INSERT INTO nodes(id,universe,kind,name,content,signature) VALUES(?,?,?,?,?,?)",
            ("F1", "__reality__", "fact", "", "café schedule updated", "sf1"),
        )
        g.store.db.execute(
            "INSERT INTO documents(id,universe,doc,chunk,hash,body) VALUES(?,?,?,?,?,?)",
            ("S_ZH", "__reality__", "zh", "0", "hzh", "预算审批通过"),
        )
        g.store.db.commit()
        out = g.search("alpha_kw", mode="keyword", kind="entity", limit=5)
        lines = [ln for ln in out.splitlines() if ln.startswith("[id:")]
        top_ids = {ln.split("]")[0].split(":")[1] for ln in lines[:2]}
        assert top_ids == {"E_ALIAS", "E_EXACT"}
        assert g.search("   ", mode="keyword", kind="entity", limit=5) == "(none)"
        assert "[id:F1]" in g.search("café", mode="keyword", kind="fact", limit=5)
        assert "[id:S_ZH]" in g.search("预算", mode="keyword", kind="chunk", limit=5)
        assert event_time_label({"raw": "", "start": "2024-01-01", "end": None, "precision": "range"}) == "[interval 2024-01-01 to ? exclusive]"
    finally:
        g.shutdown()


def test_fit_final_payload_preserves_checkpoints_dates_ledger_and_remaining_chars():
    # 1) Partial checkpoint eviction keeps dict structure, note, total, shown, and endpoints.
    ctx_cp = {
        "derived_checkpoints": {
            "note": "episodic digests",
            "total": 5,
            "shown": 5,
            "items": [
                {"stage": f"doc:{i}", "label": f"S{i}", "summary": "summary " * 180}
                for i in range(5)
            ],
        },
        "review_originals": ["R1"],
        "observations": [{"ref": "R1", "text": "short", "remaining_chars": 0}],
    }
    p_cp = AnswerInput(
        question="q", context=json.dumps(ctx_cp), preferences=(), termination="finalized"
    )
    stats_cp: dict[str, int] = {}
    fitted_cp, _, trimmed_cp = fit_final_payload(
        p_cp, RequestBudget(window=9000, strict=False, output=500), stats=stats_cp
    )
    assert trimmed_cp is True
    assert stats_cp.get("drop_cp_item", 0) >= 1
    cp_after = json.loads(fitted_cp.context).get("derived_checkpoints")
    assert isinstance(cp_after, dict)
    assert cp_after["note"] == "episodic digests"
    assert cp_after["total"] == 5
    assert cp_after["shown"] == len(cp_after["items"])
    stages = [it["stage"] for it in cp_after["items"]]
    assert "doc:0" in stages and "doc:4" in stages

    # Tight budget removes derived_checkpoints cleanly without leaving a truncated str.
    fitted_cp2, _, _ = fit_final_payload(
        p_cp, RequestBudget(window=6000, strict=False, output=500)
    )
    assert "derived_checkpoints" not in json.loads(fitted_cp2.context)

    # 2) Dated endpoints protected even at tail of review_originals; evidence_lanes pruned.
    ctx_dt = {
        "review_originals": ["R_MID1", "R_MID2", "R_MID3", "R_OLD", "R_NEW"],
        "evidence_lanes": {"originals": ["R_MID1", "R_MID2", "R_MID3", "R_OLD", "R_NEW"]},
        "observations": [
            {"ref": "R_OLD", "frame": "s1#1 time=exact(2024-01-01) place=unknown", "text": "old " * 180},
            {"ref": "R_MID1", "frame": "s2#2 time=exact(2024-03-01) place=unknown", "text": "mid1 " * 180},
            {"ref": "R_MID2", "frame": "s3#3 time=exact(2024-05-01) place=unknown", "text": "mid2 " * 180},
            {"ref": "R_MID3", "frame": "s4#4 time=exact(2024-07-01) place=unknown", "text": "mid3 " * 180},
            {"ref": "R_NEW", "frame": "s5#5 time=exact(2024-12-31) place=unknown", "text": "new " * 180},
        ],
    }
    p_dt = AnswerInput(
        question="q", context=json.dumps(ctx_dt), preferences=(), termination="finalized"
    )
    stats_dt: dict[str, int] = {}
    fitted_dt, _, trimmed_dt = fit_final_payload(
        p_dt, RequestBudget(window=8000, strict=False, output=500), stats=stats_dt
    )
    assert trimmed_dt is True
    assert stats_dt.get("drop_rev", 0) >= 1
    dt_after = json.loads(fitted_dt.context)
    kept_refs = {it["ref"] for it in dt_after["observations"]}
    assert "R_OLD" in kept_refs and "R_NEW" in kept_refs
    assert set(dt_after["evidence_lanes"]["originals"]) == kept_refs

    # 3a) Truncating observation text updates remaining_chars & truncated=True; bad remaining_chars coerced.
    orig_text = "evidence " * 1400
    ctx_tr = {
        "review_originals": ["R1"],
        "observations": [{"ref": "R1", "text": orig_text, "remaining_chars": "bad"}],
    }
    p_tr = AnswerInput(
        question="q", context=json.dumps(ctx_tr), preferences=(), termination="finalized"
    )
    stats_tr: dict[str, int] = {}
    fitted_tr, _, trimmed_tr = fit_final_payload(
        p_tr, RequestBudget(window=6000, strict=False, output=500), stats=stats_tr
    )
    assert trimmed_tr is True
    assert stats_tr.get("slice_text", 0) >= 1
    obs0 = json.loads(fitted_tr.context)["observations"][0]
    assert obs0["truncated"] is True
    assert len(obs0["text"]) + obs0["remaining_chars"] == len(orig_text)

    # 3b) Malformed non-list review_originals does not crash or split "R1" into ["R", "1"].
    ctx_bad = {
        "review_originals": "R1",
        "observations": [{"ref": "R1", "text": orig_text, "remaining_chars": 0}],
    }
    stats_bad: dict[str, int] = {}
    fit_final_payload(
        AnswerInput(
            question="q", context=json.dumps(ctx_bad), preferences=(), termination="finalized"
        ),
        RequestBudget(window=6000, strict=False, output=500),
        stats=stats_bad,
    )
    assert stats_bad.get("drop_non_rev", 0) == 1

    # 4) Empty obs_list with large stage_ledger evicts ledger cleanly; duplicate refs kept if one survives.
    ctx_lg = {
        "stage_ledger": [{"doc": f"d{i}", "summary": "s " * 200} for i in range(6)],
        "observations": [],
    }
    p_lg = AnswerInput(
        question="q", context=json.dumps(ctx_lg), preferences=(), termination="finalized"
    )
    stats_lg: dict[str, int] = {}
    fitted_lg, _, _ = fit_final_payload(
        p_lg, RequestBudget(window=6000, strict=False, output=500), stats=stats_lg
    )
    assert stats_lg.get("drop_ledger", 0) >= 1
    assert len(json.loads(fitted_lg.context)["stage_ledger"]) < 6

    # 4b) Duplicate ref in obs_list keeps ref metadata when one copy survives.
    ctx_dup = {
        "review_originals": ["R1", "R2", "R3", "R4", "R5"],
        "evidence_lanes": {"originals": ["R1", "R2", "R3", "R4", "R5"]},
        "observations": [
            {"ref": "R1", "text": "a" * 200},
            {"ref": "R2", "text": "b" * 200},
            {"ref": "R3", "text": "c" * 200},
            {"ref": "R4", "text": "d" * 200},
            {"ref": "R5", "text": "e" * 300},
            {"ref": "R5", "text": "e_keep"},
        ],
    }
    fitted_dup, _, _ = fit_final_payload(
        AnswerInput(
            question="q", context=json.dumps(ctx_dup), preferences=(), termination="finalized"
        ),
        RequestBudget(window=7000, strict=False, output=500),
    )
    dup_after = json.loads(fitted_dup.context)
    assert any(it["ref"] == "R5" for it in dup_after["observations"])
    assert "R5" in dup_after["review_originals"]
    assert "R5" in dup_after["evidence_lanes"]["originals"]

    # 5) Tight extra_margin / working never raises ValueError("No room for input").
    p_tiny = AnswerInput(question="q", context="", preferences=(), termination="finalized")
    try:
        fit_final_payload(
            p_tiny,
            RequestBudget(window=10000, working=2000, output=1000, margin=500, strict=False),
        )
    except ValueError as exc:
        assert "No room for input" not in str(exc)


def test_chrono_key_separates_dated_undated_sequenced_and_unsequenced():
    state = QueryState(attention=Attention("Order all sessions"), guidance=False)
    # R1 has neither; R2 is undated session 1; R3 has time_mode=unknown (treated as undated seq 2); R4 is dated later.
    state.records["R1"] = Record(focus="main", label="search x", text="plain")
    state.records["R2"] = Record(focus="main", label="read_source S1", text="[id:S1] early undated")
    state.records["R3"] = Record(focus="main", label="read_source S2", text="[id:S2] unknown mode")
    state.records["R4"] = Record(focus="main", label="read_source S3", text="[id:S3] later dated")
    for ref in ("R1", "R2", "R3", "R4"):
        state.recent.append(ref)
        state.attention.sources.add(ref)
    state.attention.source_docs_map["R2"] = 1
    state.attention.source_docs_map["R3"] = 2
    state.attention.source_frames["R3"] = {"time_value": "2020-01-01", "time_mode": "unknown"}
    state.attention.source_docs_map["R4"] = 3
    state.attention.source_frames["R4"] = {"time_value": "2024-06-01", "time_mode": "exact"}
    state.prepare_review(final=True)
    obj = json.loads(state.project(18000, state.ranked_refs()))
    assert [it["ref"] for it in obj["observations"]] == ["R4", "R2", "R3", "R1"]
    assert "followed by undated sequenced" in obj["ordering_note"]
    assert "frame/source" in obj["ordering_note"]
    low = json.loads(state.project(400, state.ranked_refs()))
    if "ordering_note" in low:
        assert "frame/source" not in low["ordering_note"]


def test_loop_call_answerer_budget_modes_and_plain_text(tmp_path):
    g = Graph(str(tmp_path / "loop.db"))
    try:
        big_ctx = json.dumps(
            {
                "review_originals": ["R1"],
                "observations": [
                    {"ref": "R1", "text": "keep me"},
                    {"ref": "R2", "text": "noise " * 1500},
                ],
            }
        )
        seen: list[str] = []

        def unmanaged_ans(payload: AnswerInput) -> str:
            seen.append(payload.context)
            return "ok"

        agent = MemoryAgent(
            g,
            llm=lambda _p: {"content": "unused"},
            request_budget=RequestBudget(window=6000, strict=False, output=500),
            answerer=unmanaged_ans,
        )
        events: list[ContextEvent] = []
        reply, _, applied = agent._call_answerer("q", big_ctx, "finalized", [], events=events)
        assert applied is True and reply == "ok"
        assert len(seen[0]) < len(big_ctx)
        assert any(e.kind == "answerer_trimmed" for e in events)

        # Plain-text non-JSON legacy context passes through untouched.
        plain_seen: list[str] = []
        agent_plain = MemoryAgent(
            g,
            llm=lambda _p: {"content": "unused"},
            request_budget=RequestBudget(window=6000, strict=False, output=500),
            answerer=lambda p: (plain_seen.append(p.context) or "ok"),
        )
        agent_plain._call_answerer("q", "plain text context", "implicit", [])
        assert plain_seen[0] == "plain text context"

        # manages_budget=True without .budget is NOT trimmed to smaller search budget.
        seen_managed: list[str] = []

        def managed_ans(payload: AnswerInput) -> str:
            seen_managed.append(payload.context)
            return "ok"

        managed_ans.manages_budget = True
        agent2 = MemoryAgent(
            g,
            llm=lambda _p: {"content": "unused"},
            request_budget=RequestBudget(window=6000, strict=False, output=500),
            answerer=managed_ans,
        )
        agent2._call_answerer("q", big_ctx, "finalized", [])
        assert seen_managed[0] == big_ctx

        # manages_budget=True WITH .budget trims to the declared budget.
        seen_decl: list[str] = []

        def decl_ans(payload: AnswerInput) -> str:
            seen_decl.append(payload.context)
            return "ok"

        decl_ans.manages_budget = True
        decl_ans.budget = RequestBudget(window=6000, strict=False, output=500)
        agent3 = MemoryAgent(
            g,
            llm=lambda _p: {"content": "unused"},
            request_budget=RequestBudget(window=50000, strict=False, output=4096),
            answerer=decl_ans,
        )
        agent3._call_answerer("q", big_ctx, "finalized", [])
        assert len(seen_decl[0]) < len(big_ctx)
    finally:
        g.shutdown()
