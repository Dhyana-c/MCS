"""Regression tests for the follow-up audit round after 8264440."""

from __future__ import annotations

import sys

import pytest

from mcs import Graph, RequestBudget, create_mcs


def test_create_mcs_rejects_kwargs_that_are_class_attributes(tmp_path, monkeypatch):
    monkeypatch.setenv("MCS_NO_DOTENV", "1")
    monkeypatch.setenv("MCS_API_KEY", "sk-test")
    monkeypatch.setenv("MCS_ALLOW_ESTIMATE", "1")
    for name in ("from_file", "knowledge_graph"):
        with pytest.raises(TypeError, match=f"Unknown MCS configuration: {name}"):
            create_mcs("deepseek", db_path=str(tmp_path / "x.db"), **{name: "x"})


def test_agent_main_rejects_unknown_arguments():
    from mcs_agent.__main__ import main

    with pytest.raises(SystemExit, match="unrecognized arguments") as exc:
        main(["serve", "--demo"])
    assert "mcs serve" in str(exc.value)


def test_mcs_cli_rejects_inapplicable_global_options(tmp_path, monkeypatch):
    import mcs.__main__ as cli

    monkeypatch.setenv("MCS_NO_DOTENV", "1")
    monkeypatch.setenv("MCS_API_KEY", "mock")
    monkeypatch.setenv("MCS_ALLOW_ESTIMATE", "1")
    monkeypatch.delenv("MCS_EMBEDDING", raising=False)
    db = tmp_path / "m.db"
    Graph(str(db)).shutdown()
    doc = tmp_path / "a.txt"
    doc.write_text("hello", encoding="utf-8")
    for argv in (
        ["plan", "--db", str(db), "--model", "test", "--html", str(tmp_path / "x.html")],
        ["plan", "--db", str(db), "--model", "test", "--split-rounds", "2"],
        ["ingest", str(doc), "--db", str(db), "--model", "test", "--checkpoint", str(tmp_path / "jobs")],
    ):
        monkeypatch.setattr(sys, "argv", ["mcs", *argv])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2


def test_mcp_legacy_mode_rejects_host_native_only_flags(tmp_path):
    from mcs_mcp.server import main as mcp_main

    config = tmp_path / "mcs.yaml"
    config.write_text("preset: knowledge_graph\n", encoding="utf-8")
    assert mcp_main(["--config", str(config), "--db", str(tmp_path / "x.db")]) == 2
    assert mcp_main(["--config", str(config), "--tools", "full"]) == 2


def test_bindings_cannot_be_combined_with_anchored_or_exclude_keys():
    graph = Graph(":memory:", budget=RequestBudget(strict=False))
    try:
        empty = {"entities": [], "facts": [], "events": []}
        for extra in ({"anchored": {"e1": "E1"}}, {"exclude_keys": ["E1"]}):
            with pytest.raises(ValueError, match="bindings"):
                graph.ingest("hello world", data=empty, bindings={}, **extra)
    finally:
        graph.shutdown()
