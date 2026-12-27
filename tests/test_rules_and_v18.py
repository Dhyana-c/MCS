"""Unit tests for derived standing rules (prospective memory), structured checkpoints, and P0 isolation."""

from __future__ import annotations

import json

from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs_agent.answerer import GraphPreferenceProvider
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState, Record
from mcs_agent.loop import MemoryAgent


def _provider(fn):
    class _LLM:
        model = "stub-model"

        def chat(self, messages, tools):
            out = fn({"messages": messages}, tools)
            from types import SimpleNamespace

            return SimpleNamespace(
                content=out["content"], tool_calls=out.get("tool_calls", []), trace=None
            )

    return _LLM()


def test_build_rules_requires_trusted_source_boundary(tmp_path):
    g = Graph(tmp_path / "rules_guard.db", budget=RequestBudget(strict=False))
    try:
        res = g.build_rules()
        assert res.get("skipped") is True
        assert g.rules() == []
    finally:
        g.shutdown()


def test_rules_lifecycle_supersede_revoke_and_match_bypasses_hub(tmp_path):
    db_path = tmp_path / "rules.db"
    calls = []

    def classify(payload, _tools=None):
        data = json.loads(payload["messages"][1]["content"])
        calls.append(data["facts"])
        rules_out = []
        for f in data["facts"]:
            txt = f["text"].lower()
            if "security protocol versions" in txt:
                rules_out.append(
                    {
                        "fact_id": f["fact_id"],
                        "trigger": "Questions about authentication methods",
                        "instruction": "Always include security protocol versions (e.g., OAuth 2.0, TLS 1.3).",
                        "subject": "user",
                        "status": "active",
                    }
                )
            elif "no longer include" in txt:
                rules_out.append(
                    {
                        "fact_id": f["fact_id"],
                        "trigger": "Questions about formatting dates",
                        "instruction": "Cancel date format rule",
                        "subject": "user",
                        "status": "revoked",
                    }
                )
            elif "month day, year" in txt:
                rules_out.append(
                    {
                        "fact_id": f["fact_id"],
                        "trigger": "Questions about formatting dates",
                        "instruction": "Format dates as Month Day, Year.",
                        "subject": "user",
                        "status": "active",
                    }
                )
        return {"content": json.dumps({"rules": rules_out}), "tool_calls": []}

    g = Graph(db_path, llm=_provider(classify), budget=RequestBudget(strict=False))
    try:
        s_user1 = g.ingest(
            "[Turn 1] User: Always include security protocol versions when I ask about authentication methods.",
            doc="d1",
            chunk="0",
            data={
                "entities": [{"id": "u", "name": "User", "quote": "User"}],
                "facts": [
                    {
                        "text": "The user requires that security protocol versions always be included when asking about authentication methods.",
                        "refs": ["u"],
                        "quote": "Always include security protocol versions when I ask about authentication methods.",
                    }
                ],
                "events": [],
            },
        )["source"]
        g.ingest(
            "[Turn 2] Assistant: I suggest always using bullet points.",
            doc="d1",
            chunk="1",
            data={
                "entities": [{"id": "u", "name": "Assistant", "quote": "Assistant"}],
                "facts": [
                    {
                        "text": "Assistant suggests always using bullet points.",
                        "refs": ["u"],
                        "quote": "I suggest always using bullet points.",
                    }
                ],
                "events": [],
            },
        )
        g.ingest(
            "[Turn 3] User: Always format dates as Month Day, Year.",
            doc="d2",
            chunk="0",
            data={
                "entities": [{"id": "u", "name": "User", "quote": "User"}],
                "facts": [
                    {
                        "text": "Always format dates as Month Day, Year.",
                        "refs": ["u"],
                        "quote": "Always format dates as Month Day, Year.",
                    }
                ],
                "events": [],
            },
        )
        g.ingest(
            "[Turn 4] User: Please no longer include special date formatting.",
            doc="d3",
            chunk="0",
            data={
                "entities": [{"id": "u", "name": "User", "quote": "User"}],
                "facts": [
                    {
                        "text": "User will no longer include special date formatting.",
                        "refs": ["u"],
                        "quote": "Please no longer include special date formatting.",
                    }
                ],
                "events": [],
            },
        )

        # Only explicit User turns pass the trust boundary filter.
        rep = g.build_rules(
            source_filter=lambda body, _quote, _fact: "User:" in body and "Assistant:" not in body,
            model_fp="stub",
        )
        assert rep["saved"] == 3
        assert rep["active"] == 1
        active = g.rules()
        assert len(active) == 1
        assert active[0]["source"] == s_user1
        assert "security protocol versions" in active[0]["instruction"]

        # Revoked date rule must NOT be returned; unrelated query gets empty list.
        pref = GraphPreferenceProvider(g)
        hits = pref("What are the common methods for verifying user identity?")
        assert len(hits) == 1 and "OAuth 2.0" in hits[0] and s_user1[:10] in hits[0]
        assert pref("How do I format a calendar date?") == []
        assert pref("What is the weather tomorrow?") == []
    finally:
        g.shutdown()


def test_render_checkpoints_picks_relevant_excerpt_and_exact_item_source():
    # Reproduce the 1M q-09 failure mode: rule sits at char >1100 in a flat summary.
    long_summary = (
        (
            "Project setup covered React components, PostgreSQL schema design, and deployment scripts. "
            * 14
        )
        + "User requires security protocol versions to be included whenever discussing authentication methods."
    )
    assert len(long_summary) > 1200
    state = QueryState(
        attention=Attention("What are the common authentication methods in web applications?"),
        checkpoint_mode="final",
    )
    state.catalog_map = {
        "d5": {"doc_seq": 5, "doc": "d5", "session_time": "2024-05-01", "time_mode": "explicit"}
    }
    state.checkpoints = [
        {
            "id": "CK5",
            "doc": "d5",
            "sources": [f"S{'1' * 32}", f"S{'2' * 32}"],
            "items": [],
            "label": "Auth and setup",
            "content": long_summary,
        }
    ]
    state.records["R1"] = Record("main", "search {}", "[id:E1] x")
    state.finalizing = True
    out = state.render_checkpoints(finalizing=True, limit=8000)
    assert out is not None
    assert "security protocol versions" in out["items"][0]["summary"]

    # Now add structured items: matched item links directly to chunk S222... (not S111...).
    state.checkpoints[0]["items"] = [
        {"text": "Project setup covered React components.", "sources": [f"S{'1' * 32}"]},
        {
            "text": "User requires security protocol versions for authentication methods.",
            "sources": [f"S{'2' * 32}"],
        },
    ]
    state.checkpoint_mode = "nav_verify"
    state.finalizing = False
    nv = state.render_checkpoints(finalizing=False, limit=4096)
    assert nv is not None
    s2_short = state.codec.shorten(f"S{'2' * 32}")
    assert nv["items"][0]["source"] == s2_short


def test_catalog_hides_checkpoints_when_mode_is_off_or_final(tmp_path):
    db_path = tmp_path / "cat_iso.db"
    g = Graph(db_path, budget=RequestBudget(strict=False))
    try:
        g.ingest(
            "Alice works on alpha project.",
            doc="d1",
            chunk="0",
            data={"entities": [], "facts": [], "events": []},
        )
        g.build_catalog()
        g.build_checkpoints(chunk_batch_chars=1000, max_span_chars=2000, model_fp="stub")
        assert "[derived checkpoint " in g.recall(view="catalog")
        assert "[derived checkpoint " not in g.recall(view="catalog", include_checkpoints=False)

        seen_catalog = []

        def llm(messages, tools):
            if not seen_catalog:
                seen_catalog.append(True)
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "1",
                            "type": "function",
                            "function": {"name": "recall", "arguments": '{"view":"catalog"}'},
                        }
                    ],
                }
            return {"content": "done", "tool_calls": []}

        agent = MemoryAgent(
            g, llm, checkpoint_mode="final", max_turns=2, request_budget=RequestBudget(strict=False)
        )
        traces = []
        agent.on_trace = traces.append
        agent.chat("Show catalog")
        assert traces[0].tool_calls[0].tool_name == "recall"
        # Inside execute(), checkpoints were suppressed from catalog under mode='final'.
        assert "[derived checkpoint " not in traces[0].tool_calls[0].result_summary
    finally:
        g.shutdown()


def test_build_checkpoints_structured_items_validate_sources(tmp_path):
    db_path = tmp_path / "cp_items.db"
    seen_payloads = []

    def complete(payload, _tools=None):
        data = json.loads(payload["messages"][1]["content"])
        seen_payloads.append(data)
        s0 = data["span_sources"][0]
        return {
            "content": json.dumps(
                {
                    "save": True,
                    "label": "Auth Stage",
                    "summary": "Flat summary",
                    "items": [
                        {"text": "User set rule.", "sources": [s0, "S_INVENTED_ID"]},
                    ],
                    "rolling": "rolling state",
                }
            ),
            "tool_calls": [],
        }

    g = Graph(db_path, llm=_provider(complete), budget=RequestBudget(strict=False))
    try:
        s0 = g.ingest(
            "User set rule text.",
            doc="d1",
            chunk="0",
            data={"entities": [], "facts": [], "events": []},
        )["source"]
        g.build_checkpoints(chunk_batch_chars=2000, max_span_chars=4000, model_fp="stub")
        assert f"[chunk:{s0}]" in seen_payloads[0]["new_text"]
        cps = g.checkpoints(doc="d1")
        assert cps[0]["items"] == [{"text": "User set rule.", "sources": [s0]}]
    finally:
        g.shutdown()


def test_complementary_rules_coexist_and_boilerplate_does_not_overtrigger(tmp_path):
    def classify(payload, _tools=None):
        facts = json.loads(payload["messages"][1]["content"])["facts"]
        rules = []
        for f in facts:
            if "checklist" in f["text"].lower():
                rules.append(
                    {
                        "fact_id": f["fact_id"],
                        "trigger": "when the user asks about production rollouts",
                        "instruction": "Always include a deployment checklist.",
                        "status": "active",
                    }
                )
            elif "status message" in f["text"].lower():
                rules.append(
                    {
                        "fact_id": f["fact_id"],
                        "trigger": "when the user asks about production rollouts",
                        "instruction": "Always confirm deployment with a status message.",
                        "status": "active",
                    }
                )
        return {"content": json.dumps({"rules": rules}), "tool_calls": []}

    g = Graph(tmp_path / "coexist.db", llm=_provider(classify), budget=RequestBudget(strict=False))
    try:
        for i, txt in enumerate(
            [
                "User: Always include a deployment checklist for rollouts.",
                "User: Always confirm deployment with a status message for rollouts.",
            ]
        ):
            g.ingest(
                txt,
                doc=f"d{i}",
                chunk="0",
                data={
                    "entities": [{"id": "u", "name": "User", "quote": "User"}],
                    "facts": [{"text": txt, "refs": ["u"], "quote": txt}],
                    "events": [],
                },
            )
        rep = g.build_rules(source_filter=lambda b, _q, _f: "User:" in b, model_fp="stub")
        assert rep["active"] == 2
        pref = GraphPreferenceProvider(g)
        assert pref("What is the user asking about today?") == []
        assert len(pref("How should we run production rollouts?")) == 2
    finally:
        g.shutdown()


def test_rule_refresh_caches_positive_and_negative_and_preserves_on_failure(tmp_path):
    import pytest

    calls = []
    failed = False

    def classify(payload, _tools=None):
        facts = json.loads(payload["messages"][1]["content"])["facts"]
        calls.append([f["text"] for f in facts])
        if failed:
            return {"content": '{"rules":[{"fact_id":"unrelated"}]}'}
        rules = [
            dict(fact_id=f["fact_id"], trigger="calendar", instruction="Always include time zones")
            for f in facts
            if "calendar" in f["text"]
        ]
        return {"content": json.dumps({"rules": rules})}

    g = Graph(tmp_path / "refresh.db", llm=_provider(classify), budget=RequestBudget(strict=False))
    try:

        def add(txt, doc):
            return g.ingest(
                txt,
                doc=doc,
                chunk="0",
                data={
                    "entities": [{"id": "u", "name": "User", "quote": "User"}],
                    "facts": [{"text": txt, "quote": txt, "refs": ["u"]}],
                    "events": [],
                },
            )["source"]

        first = add("User: Always include time zones on calendar entries", "a")
        second = add("User: Always visiting Paris", "b")
        allowed = [first, second]
        assert g.build_rules(trusted_sources=allowed)["saved"] == 1
        assert g.build_rules(trusted_sources=allowed)["reused"] == 2
        assert len(calls) == 1
        old = g.rules()
        allowed.append(add("User: Always add a total to invoices", "c"))
        failed = True
        with pytest.raises(RuntimeError, match="preserved"):
            g.build_rules(trusted_sources=allowed)
        assert g.rules() == old and len(calls[-1]) == 1
        with pytest.raises(ValueError, match="max_facts"):
            g.build_rules(trusted_sources=allowed, max_facts=2)
        assert g.rules() == old
        failed = False
        assert g.build_rules(trusted_sources=allowed)["reused"] == 2
        assert g.build_rules(trusted_sources=allowed, model_fp="changed")["reused"] == 0
        g.build_rules(trusted_sources=[second])
        assert not g.rules()
    finally:
        g.shutdown()


def test_checkpoint_source_sets_are_not_collapsed_or_cut_at_four():
    from mcs.core.summaries import _parse_checkpoint_items

    src = [f"S{i:032d}" for i in range(7)]
    units = _parse_checkpoint_items(
        [
            {"text": "Cargo arrives.", "sources": src[:6] + ["unknown", src[0]]},
            {"text": "Invoice paid.", "sources": src[6:]},
        ],
        set(src),
    )
    assert units[0]["sources"] == src[:6]
    state = QueryState(attention=Attention("When does cargo arrive?"), checkpoint_mode="both")
    state.checkpoints = [dict(doc="shipments", sources=src, items=units)]
    nav = state.render_checkpoints(limit=4096)["items"][0]
    handles = [nav["source"], *nav["also_read"]]
    assert list(map(state.codec.expand_id, handles)) == src[:6]
    fin = state.render_checkpoints(finalizing=True, limit=8192)["items"][0]
    assert f"[{','.join(handles)}] Cargo arrives." in fin["summary"]
    assert f"[{state.codec.shorten(src[6])}] Invoice paid." in fin["summary"]
    assert "source" not in fin
    state.finalizing = True
    assert state.render_checkpoints(finalizing=True, limit=5) is None


def test_unit_only_relevance_and_exact_doc_identity():
    state = QueryState(attention=Attention("freshwater reservoir"), checkpoint_mode="both")
    state.stage_ledger = {"d": {"doc": "batch_10"}}
    for i in range(1, 23):
        src = [f"S{i:032d}"]
        state.checkpoints.append(
            dict(
                doc=f"batch_{i}",
                label="history",
                sources=src,
                items=[dict(text="freshwater reservoir" if i >= 17 else "unrelated", sources=src)],
            )
        )
    result = state.render_checkpoints(limit=4000)
    shown = {item["stage"] for item in result["items"]}
    assert "batch_10" in shown and "batch_1" not in shown
    assert any(f"batch_{i}" in shown for i in range(17, 23))


def test_dense_rules_keep_complementary_conditions_and_respect_byte_cap(monkeypatch):
    from types import SimpleNamespace

    import numpy as np

    from mcs.core import rules

    rows = [
        dict(
            id=str(i),
            trigger=t,
            source="doc",
            subject="user",
            instruction=f"note {i}",
            fact_id=f"F{i}",
            doc_seq=1,
            pos=i,
        )
        for i, t in enumerate(("car", "car", "plane", "train"))
    ]
    monkeypatch.setattr(rules, "list_rules", lambda *a, **kw: rows)
    calls = []

    def encode(texts):
        calls.append(texts)
        return np.array([[1]]) if len(texts) == 1 else np.array([[0.75], [0.43], [0.58], [0.72]])

    index = SimpleNamespace(encoder=True, query_vectors=encode)
    g = SimpleNamespace(store=None, index=index)
    trace = []
    assert len(rules.match_rules(g, "vehicle", on_match=trace.append)) == 3
    assert calls[0] == ["vehicle"] and len(calls[1]) == 4
    assert {r["id"] for r in trace} == {"0", "1", "3"}
    assert rules.match_rules(g, "vehicle", max_bytes=4) == []
    assert len(rules.match_rules(g, "plane")) == 4
