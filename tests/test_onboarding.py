"""Tests for unified onboarding: config/.env, doctor, quickstart story, demo Web UI, and mcs CLI."""

from __future__ import annotations

import json
import sys

from fastapi.testclient import TestClient

import mcs_cli
from mcs.core.config_env import load_dotenv, resolve_settings
from mcs.core.graph import Graph
from mcs.core.ingest import validate
from mcs.core.quickstart import get_quickstart_story, load_quickstart_demo
from mcs_agent.app import build_agent_from_env, build_demo_agent, create_app


def test_unified_settings_and_dotenv_loading(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "MCS_PROVIDER=openai\n"
        "MCS_MODEL=gpt-4o-mini\n"
        "MCS_API_KEY='sk-dotenv'\n"
        "MCS_DB=./custom.db\n"
        "MCS_ALLOW_ESTIMATE=1\n",
        encoding="utf-8",
    )
    for key in (
        "MCS_PROVIDER",
        "MCS_MODEL",
        "MCS_API_KEY",
        "MCS_BASE_URL",
        "MCS_DB",
        "MCS_ALLOW_ESTIMATE",
        "MCS_NO_DOTENV",
        "AGENT_LLM_PROVIDER",
        "AGENT_LLM_MODEL",
        "AGENT_LLM_API_KEY",
        "AGENT_LLM_BASE_URL",
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    assert load_dotenv(env_file) is True
    settings = resolve_settings(load_env_file=False)
    assert settings.provider == "openai"
    assert settings.model == "gpt-4o-mini"
    assert settings.api_key == "sk-dotenv"
    assert settings.base_url == "https://api.openai.com/v1"
    assert settings.db_path == "./custom.db"
    assert settings.allow_estimate is True


def test_legacy_env_names_fall_back_only_for_their_provider(monkeypatch):
    legacy = (
        "MCS_PROVIDER",
        "MCS_MODEL",
        "MCS_API_KEY",
        "MCS_BASE_URL",
        "MCS_AUTH_TOKEN",
        "MCS_NO_DOTENV",
        "AGENT_LLM_PROVIDER",
        "AGENT_LLM_MODEL",
        "AGENT_LLM_API_KEY",
        "AGENT_LLM_BASE_URL",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_MODEL",
        "DEEPSEEK_BASE_URL",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_MODEL",
        "ANTHROPIC_BASE_URL",
        "MCS_LLM_PROVIDER",
    )
    for key in legacy:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MCS_NO_DOTENV", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-legacy")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-chat")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://proxy.example/v1")

    deepseek = resolve_settings(load_env_file=False, provider="deepseek")
    assert (deepseek.model, deepseek.api_key, deepseek.base_url) == (
        "deepseek-chat",
        "sk-legacy",
        "https://proxy.example/v1",
    )
    # Provider-specific legacy names never leak into another provider.
    other = resolve_settings(load_env_file=False, provider="openai", model="gpt-4o-mini")
    assert other.api_key == "" and other.base_url == "https://api.openai.com/v1"

    monkeypatch.setenv("MCS_LLM_PROVIDER", "claude")
    assert resolve_settings(load_env_file=False).provider == "claude"


def test_quickstart_stories_pass_grounding_validation_and_load_offline():
    for lang in ("en", "zh"):
        story = get_quickstart_story(lang)
        for doc_name, text in story.documents:
            validate(text, story.extractions[doc_name])
        graph = Graph(":memory:")
        try:
            loaded = load_quickstart_demo(graph, lang=lang)
            assert loaded["documents"] == 3
            assert graph.store.rows("SELECT count(*) FROM nodes WHERE kind='entity'")[0][0] >= 4
            assert graph.store.rows("SELECT count(*) FROM nodes WHERE kind='fact'")[0][0] == 4
            assert graph.store.rows("SELECT count(*) FROM active_events")[0][0] == 2
        finally:
            graph.shutdown()


def test_demo_web_app_supports_all_four_panels():
    agent = build_demo_agent(lang="en")
    try:
        client = TestClient(create_app(agent, mode="demo", demo_lang="en"))
        meta = client.get("/meta").json()
        assert meta["mode"] == "demo"
        assert len(meta["sample_questions"]) == 2

        root = client.get("/graph/expand").json()
        assert root["nodes"]
        first_id = root["nodes"][0]["id"]
        assert client.get("/graph/expand", params={"node_id": first_id}).status_code == 200
        assert client.get("/source", params={"node_id": first_id}).status_code == 200
        assert len(client.get("/events").json()["events"]) == 2

        r_chat = client.post("/chat", json={"message": meta["sample_questions"][0]})
        assert r_chat.status_code == 200
        assert "Marketing" in r_chat.json()["reply"]
        assert "R&D" in r_chat.json()["reply"]
        assert "Bob" in r_chat.json()["reply"]

        trace = client.get("/trace/latest").json()["trace"]
        assert trace is not None
        assert len(trace["tool_calls"]) >= 2

        other = client.post("/chat", json={"message": "What is the weather?"})
        assert "Offline demo" in other.json()["reply"]
        r_gap = client.post("/chat", json={"message": meta["sample_questions"][1]})
        assert r_gap.status_code == 200
        assert "no source evidence" in r_gap.json()["reply"].lower()

        assert client.post("/demo/load", json={"lang": "zh"}).status_code == 200
        questions = client.get("/meta").json()["sample_questions"]
        assert "张三" in client.post("/chat", json={"message": questions[0]}).json()["reply"]
        assert "无法回答" in client.post("/chat", json={"message": questions[1]}).json()["reply"]
        assert client.post("/ingest", json={"title": "x.txt", "text": "hello"}).status_code == 400
    finally:
        agent.memory.shutdown()


def test_build_agent_from_unified_env_without_yaml(monkeypatch, tmp_path):
    for key in (
        "MCS_CONFIG",
        "AGENT_LLM_API_KEY",
        "AGENT_LLM_MODEL",
        "AGENT_LLM_PROVIDER",
        "AGENT_LLM_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MCS_NO_DOTENV", "1")
    monkeypatch.setenv("MCS_PROVIDER", "deepseek")
    monkeypatch.setenv("MCS_MODEL", "deepseek-v4-flash")
    monkeypatch.setenv("MCS_API_KEY", "sk-unified")
    monkeypatch.setenv("MCS_DB", str(tmp_path / "unified.db"))
    monkeypatch.setenv("MCS_ALLOW_ESTIMATE", "1")

    agent = build_agent_from_env()
    try:
        assert agent.request_budget.strict is False
        assert agent.llm.model == "deepseek-v4-flash"
        assert agent.llm.api_key == "sk-unified"
    finally:
        agent.memory.shutdown()


def test_doctor_cli_json_offline(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MCS_NO_DOTENV", "1")
    monkeypatch.setenv("MCS_PROVIDER", "deepseek")
    monkeypatch.setenv("MCS_MODEL", "deepseek-v4-flash")
    monkeypatch.setenv("MCS_API_KEY", "sk-check")
    monkeypatch.setenv("MCS_DB", str(tmp_path / "doctor.db"))
    monkeypatch.setenv("MCS_EMBEDDING_URL", "http://127.0.0.1:1/v1/embeddings")

    def no_network(*args, **kwargs):
        raise AssertionError("offline doctor must not send requests")

    monkeypatch.setattr("mcs.core.doctor._probe_embedding", no_network)
    code = mcs_cli.main(["doctor", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    names = {c["name"] for c in payload["checks"]}
    assert {
        "python",
        "core_deps",
        "llm_config",
        "database",
        "embedding_service",
        "request_budget",
    } <= names


def test_mcs_cli_demo_runs_offline(capsys):
    assert mcs_cli.main(["demo", "--lang", "zh"]) == 0
    out = capsys.readouterr().out
    assert "张三" in out and "智能平台组" in out


def test_py_version_and_cli_script_present():
    assert sys.version_info >= (3, 10)
    assert callable(mcs_cli.main)


def test_demo_paths_are_connected_and_idempotent(capsys):
    for lang in ("en", "zh"):
        assert mcs_cli.main(["demo", "--lang", lang]) == 0
        path = capsys.readouterr().out.split("[path]")[1].split("[multi-hop")[0]
        assert path.count(" → ") == 4
        graph = Graph(":memory:")
        try:
            load_quickstart_demo(graph, lang)
            load_quickstart_demo(graph, lang)
            assert graph.store.rows("SELECT count(*) FROM nodes WHERE kind='entity'")[0][0] == 6
        finally:
            graph.shutdown()


def test_live_import_and_same_origin():
    from types import SimpleNamespace

    graph = Graph(":memory:")
    graph.writer.ask = lambda *_: {"entities": [], "facts": [], "events": []}
    try:
        client = TestClient(create_app(SimpleNamespace(memory=graph)))
        assert client.post("/demo/load", json={"lang": "en"}).status_code == 403
        assert not client.get("/meta").json()["sample_questions"]
        assert (
            "access-control-allow-origin"
            not in client.get("/meta", headers={"Origin": "https://example.org"}).headers
        )
        for text in ("first", "second", "first"):
            assert client.post("/ingest", json={"text": text}).status_code == 200
        assert graph.store.rows("SELECT count(*) FROM documents")[0][0] == 2
        assert client.post("/ingest", json={"title": "x", "text": "a"}).status_code == 200
        assert client.post("/ingest", json={"title": "x", "text": "b"}).status_code == 409

        # A model extraction that cannot be grounded is reported to the page, not a bare 500.
        graph.writer.ask = lambda *_: {
            "entities": [{"id": "a", "name": "Zebra", "quote": "third"}],
            "facts": [],
            "events": [],
        }
        rejected = client.post("/ingest", json={"text": "third"})
        assert rejected.status_code == 400
        assert rejected.json()["detail"] == "Entity name does not match source"
        graph.writer.ask = lambda *_: {"entities": "not-a-list", "facts": [], "events": []}
        assert client.post("/ingest", json={"text": "fourth"}).json()["detail"] == "Incomplete extraction"
        graph.writer.ask = lambda *_: {"entities": [1], "facts": [], "events": []}
        malformed = client.post("/ingest", json={"text": "fifth"})
        assert malformed.status_code == 400
        assert "unexpected structure" in malformed.json()["detail"]
    finally:
        graph.shutdown()
