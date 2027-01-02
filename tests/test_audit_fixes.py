"""Regression tests for audited P2/P3 bugs and dead-tool cleanup."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mcs.core import provenance
from mcs.core.adapters import SourceUnit
from mcs.core.frames import FrameStack, _chunk_frame
from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs_agent.answerer import AnswerInput
from mcs_agent.app import build_agent_from_env, create_app, serialize_trace
from mcs_agent.builder import AgentConfig
from mcs_agent.codec import QueryCodec
from mcs_agent.focus import fit_final_payload
from mcs_agent.tools import BUILTIN_TOOLS
from mcs_agent.trace import ChatTrace


def test_read_source_segment_span_verifies_for_restore(tmp_path):
    g = Graph(str(tmp_path / "seg.db"))
    try:
        text = "First line.\n[Turn 1] User: Hello alpha.\n[Turn 2] Assistant: Reply beta.\n"
        g.writer.ask = lambda *_: {"entities": [], "facts": [], "events": []}
        g.ingest_document(text, "session_1", chunk_chars=500)
        g.build_catalog()
        with provenance.capture() as obs:
            rendered = g.read_source("seg:1.1")
        assert "[seg:1.1]" in rendered
        assert obs.spans
        assert provenance.verified_span(g.store, obs.spans[0]) is not None
    finally:
        g.shutdown()


def test_frame_stack_restores_parent_aside_after_nested_aside_ends():
    units = [
        SourceUnit(0, 1000, anchor_time="2024-01-01", depth=1),  # parent A
        SourceUnit(100, 200, anchor_time="2023-05-05", depth=2),  # child B
    ]
    stack = FrameStack()
    _chunk_frame(stack, units, "S1", "doc", 1, 0, 150)
    assert stack.current().depth == 2
    assert stack.current().time_value == "2023-05-05"
    # Chunk [250, 400) has no starting unit, sits inside parent A after B ended.
    frame = _chunk_frame(stack, units, "S2", "doc", 2, 250, 400)
    assert frame.depth == 1
    assert frame.time_value == "2024-01-01"


def test_codec_does_not_rewrite_doc_argument():
    codec = QueryCodec()
    real_s = "S" + "a" * 32
    assert codec.shorten(real_s) == "S1"
    expanded = codec.expand_args({"doc": "2024-S1-notes", "node_id": "S1"})
    assert expanded["doc"] == "2024-S1-notes"
    assert expanded["node_id"] == real_s


def test_embedding_mode_off_overrides_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MCS_EMBEDDING", "http")
    monkeypatch.setenv("MCS_PROVIDER", "deepseek")
    monkeypatch.setenv("MCS_MODEL", "fake-model")
    monkeypatch.setenv("MCS_API_KEY", "fake-key")
    monkeypatch.setenv("MCS_ALLOW_ESTIMATE", "1")
    monkeypatch.delenv("MCS_CONFIG", raising=False)
    with patch("mcs_agent.app.configured_embedding") as mock_emb:
        agent = build_agent_from_env(
            db_path=str(tmp_path / "off.db"),
            allow_estimate=True,
            embedding=None,
            embedding_mode="off",
        )
        try:
            mock_emb.assert_not_called()
            assert agent.memory.index.encoder is None
        finally:
            agent.memory.shutdown()


def test_agent_config_from_file_rejects_unknown_keys_and_bad_sections(tmp_path):
    bad_key = tmp_path / "bad_key.yaml"
    bad_key.write_text("allow_learns: false\n", encoding="utf-8")
    with pytest.raises(ValueError, match="allow_learns"):
        AgentConfig.from_file(str(bad_key))

    bad_tools = tmp_path / "bad_tools.yaml"
    bad_tools.write_text("tools: search\n", encoding="utf-8")
    with pytest.raises(ValueError, match="tools"):
        AgentConfig.from_file(str(bad_tools))

    str_emb = tmp_path / "str_emb.yaml"
    str_emb.write_text('embedding: "off"\n', encoding="utf-8")
    assert AgentConfig.from_file(str(str_emb)).embedding == "off"

    bool_off = tmp_path / "bool_off.yaml"
    bool_off.write_text("embedding: off\n", encoding="utf-8")
    assert AgentConfig.from_file(str(bool_off)).embedding is None

    bad_emb = tmp_path / "bad_emb.yaml"
    bad_emb.write_text("embedding: bogus\n", encoding="utf-8")
    with pytest.raises(ValueError, match="embedding"):
        AgentConfig.from_file(str(bad_emb))

    sub = tmp_path / "sub"
    sub.mkdir()
    mcs_yaml = sub / "mcs.yaml"
    mcs_yaml.write_text(
        "preset: knowledge_graph\nplugin_configs:\n  sqlite_storage:\n    path: data/mem.db\n",
        encoding="utf-8",
    )
    agent_yaml = tmp_path / "agent.yaml"
    agent_yaml.write_text("mcs_config: sub/mcs.yaml\n", encoding="utf-8")
    loaded = AgentConfig.from_file(str(agent_yaml))
    expected_db = str((sub / "data" / "mem.db").resolve())
    assert loaded.mcs_config is not None
    assert loaded.mcs_config.plugin_configs["sqlite_storage"]["path"] == expected_db

    mem_yaml = sub / "mcs_mem.yaml"
    mem_yaml.write_text(
        "preset: knowledge_graph\nplugin_configs:\n  sqlite_storage:\n    path: ':memory:'\n",
        encoding="utf-8",
    )
    agent_mem = tmp_path / "agent_mem.yaml"
    agent_mem.write_text("mcs_config: sub/mcs_mem.yaml\n", encoding="utf-8")
    loaded_mem = AgentConfig.from_file(str(agent_mem))
    assert loaded_mem.mcs_config.plugin_configs["sqlite_storage"]["path"] == ":memory:"


def test_fit_final_payload_protects_conclusion_evidence():
    ctx = {
        "conclusions": {"topic": {"evidence": ["R2"]}},
        "review_originals": ["R1"],
        "observations": [
            {"ref": "R1", "text": "keep"},
            {"ref": "R2", "text": "conclusion backing " * 200},
            {"ref": "R3", "text": "unreferenced noise " * 200},
        ],
    }
    fitted, _, trimmed = fit_final_payload(
        AnswerInput(question="q", context=json.dumps(ctx), preferences=(), termination="finalized"),
        RequestBudget(window=8000, strict=False, output=500),
    )
    assert trimmed is True
    refs = {it["ref"] for it in json.loads(fitted.context)["observations"]}
    assert "R2" in refs and "R3" not in refs


def test_unknown_ids_raise_key_error_and_source_bad_scope_returns_400(tmp_path):
    g = Graph(str(tmp_path / "k.db"))
    try:
        with pytest.raises(KeyError):
            g.supplement("S_MISSING")
        with pytest.raises(KeyError):
            g.revisions.review("REV_MISSING")
        with pytest.raises(ValueError):
            g.read_source("S_ANY", scope="bogus")

        class _StubAgent:
            memory = g
            def chat(self, msg): return msg

        app = create_app(_StubAgent(), mode="live")
        client = TestClient(app)
        assert client.get("/source", params={"node_id": "S_ANY", "scope": "bogus"}).status_code == 400
    finally:
        g.shutdown()


def test_serialize_trace_includes_context_events_and_commit_warns_work_id(tmp_path, caplog):
    from mcs_agent.trace import ContextEvent

    trace = ChatTrace(
        user_message="q",
        reply="a",
        used_refs=[],
        context_events=[ContextEvent(kind="pin", stub_no=3)],
    )
    data = serialize_trace(trace)
    assert data["context_events"] == [{"kind": "pin", "detail": "", "stub_no": 3}]
    assert {"split", "merge", "get_cross_universe_edges", "link_cross_universe"}.isdisjoint(
        BUILTIN_TOOLS
    )
    g = Graph(str(tmp_path / "w.db"))
    try:
        g.writer.ask = lambda *_: {"entities": [], "facts": [], "events": []}
        with caplog.at_level(logging.WARNING):
            g.commit_structured("hello world", work_id="alt_world")
        assert any("commit_structured(work_id=" in r.message for r in caplog.records)
    finally:
        g.shutdown()
