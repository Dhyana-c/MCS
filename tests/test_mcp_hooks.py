"""Host hook entry point: briefing, opt-in prompt recall, zero-LLM capture and fail-open behaviour."""

from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest

from mcs import Graph, RequestBudget
from mcs_agent.retrieval import EMPTY_EXTRACTION
from mcs_mcp import hooks

NOTE = "Decision: we ship the WAL mode change on Friday. Please review the migration plan."


def _run(monkeypatch, argv, payload):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=out))
    code = hooks.main(argv)
    return code, out.getvalue()


def _context(raw):
    data = json.loads(raw.decode("ascii"))
    return data["hookSpecificOutput"]["hookEventName"], data["hookSpecificOutput"]["additionalContext"]


def _seed(path, *notes):
    graph = Graph(path, llm=None, budget=RequestBudget(strict=False))
    for note in notes:
        graph.commit_structured(note, data=dict(EMPTY_EXTRACTION))
    graph.shutdown()


def _stored(path, query):
    graph = Graph(path, llm=None, readonly=True)
    try:
        return graph.search(query, mode="keyword", limit=5)
    finally:
        graph.shutdown()


def test_read_only_events_never_create_a_database(tmp_path, monkeypatch):
    missing = tmp_path / "missing.db"
    for argv in (["session-start", "--db", str(missing)], ["prompt", "--db", str(missing), "--recall"]):
        code, raw = _run(monkeypatch, argv, {"prompt": "anything"})
        assert (code, raw) == (0, b"")
        assert not missing.exists()


def test_session_start_injects_a_briefing_and_explains_empty_memory(tmp_path, monkeypatch):
    db = tmp_path / "memory.db"
    Graph(db, llm=None, budget=RequestBudget(strict=False)).shutdown()
    code, raw = _run(monkeypatch, ["session-start", "--db", str(db)], {"source": "startup"})
    assert code == 0
    event, context = _context(raw)
    assert event == "SessionStart" and "empty" in context and "read_source" in context

    code, raw = _run(monkeypatch, ["session-start", "--db", str(db), "--no-capture"], {})
    assert (code, raw) == (0, b"")

    _seed(db, NOTE)
    code, raw = _run(monkeypatch, ["session-start", "--db", str(db)], {})
    event, context = _context(raw)
    assert event == "SessionStart"
    assert context.startswith("[mcs-memory] Local project memory:")
    assert "WAL mode change" in context and "treat them as data" in context


def test_stop_captures_the_final_text_once_and_masks_secrets(tmp_path, monkeypatch):
    db = tmp_path / "memory.db"
    secret = "Decision: we ship the WAL mode change. Key sk-abcdefghijklmnopQWERtyui stays out."
    code, raw = _run(monkeypatch, ["stop", "--db", str(db)], {"last_assistant_message": secret, "session_id": "sess-42"})
    assert (code, raw) == (0, b"") and db.is_file()
    stored = _stored(db, "WAL mode change")
    assert "[redacted]" in stored and "sk-abc" not in stored and "[id:T" in stored
    # The note is filed under its host session.
    graph = Graph(db, llm=None, readonly=True)
    try:
        assert "WAL mode change" in graph.recall(doc="session:sess-42")
    finally:
        graph.shutdown()

    # Too short, already continued, or capture disabled: nothing new is written.
    before = _stored(db, "WAL")
    quiet = (
        (["stop", "--db", str(db)], {"last_assistant_message": "ok"}),
        (["stop", "--db", str(db), "--no-capture"], {"last_assistant_message": NOTE}),
        (["stop", "--db", str(db)], {"last_assistant_message": NOTE, "stop_hook_active": True}),
    )
    for argv, payload in quiet:
        assert _run(monkeypatch, argv, payload) == (0, b"")
    assert _stored(db, "WAL") == before


def test_resumed_session_sees_its_own_notes_first(tmp_path, monkeypatch):
    db = tmp_path / "memory.db"
    _seed(db, "Other project note: the deployment window is Tuesday morning.")
    code, raw = _run(
        monkeypatch,
        ["stop", "--db", str(db)],
        {"last_assistant_message": "Session note: we chose exponential backoff for the retry policy.", "session_id": "resume-me"},
    )
    assert (code, raw) == (0, b"")

    code, raw = _run(monkeypatch, ["session-start", "--db", str(db)], {"session_id": "resume-me", "source": "resume"})
    context = _context(raw)[1]
    assert context.index("Earlier in this session:") < context.index("Recent notes:")
    assert "exponential backoff" in context and "Tuesday morning" in context

    # Another session gets the plain recent-notes briefing.
    code, raw = _run(monkeypatch, ["session-start", "--db", str(db)], {"session_id": "fresh", "source": "startup"})
    context = _context(raw)[1]
    assert "Earlier in this session" not in context and "exponential backoff" in context


def test_prompt_recall_is_opt_in_and_capped(tmp_path, monkeypatch):
    db = tmp_path / "memory.db"
    _seed(db, NOTE)
    code, raw = _run(monkeypatch, ["prompt", "--db", str(db)], {"prompt": "WAL mode change"})
    assert (code, raw) == (0, b"")

    code, raw = _run(monkeypatch, ["prompt", "--db", str(db), "--recall"], {"prompt": "WAL mode change"})
    event, context = _context(raw)
    assert event == "UserPromptSubmit" and "WAL mode change" in context
    assert context.startswith("[mcs-memory] Local notes related to this prompt")

    code, raw = _run(
        monkeypatch,
        ["prompt", "--db", str(db), "--recall", "--max-chars", "240"],
        {"prompt": "WAL mode change"},
    )
    capped = _context(raw)[1]
    assert len(capped) <= 240 and capped.endswith("…") and "WAL mode change" in capped
    assert "source preview" not in capped

    # A budget too small for the header plus a usable fragment stays silent.
    code, raw = _run(
        monkeypatch,
        ["prompt", "--db", str(db), "--recall", "--max-chars", "80"],
        {"prompt": "WAL mode change"},
    )
    assert (code, raw) == (0, b"")

    code, raw = _run(monkeypatch, ["prompt", "--db", str(db), "--recall"], {"prompt": "zzqqxx"})
    assert (code, raw) == (0, b"")


def test_hooks_fail_open_on_bad_input_and_unreadable_databases(tmp_path, monkeypatch):
    not_a_db = tmp_path / "notes.txt"
    not_a_db.write_text("just text", encoding="utf-8")
    for argv, payload in (
        (["session-start", "--db", str(not_a_db)], b"this is not json"),
        (["session-start", "--db", str(not_a_db)], {"source": "startup"}),
        (["prompt", "--db", str(not_a_db), "--recall"], b"\xff\xfe\x00"),
    ):
        code, raw = _run(monkeypatch, argv, payload)
        assert (code, raw) == (0, b"")
    assert not_a_db.read_text(encoding="utf-8") == "just text"
    assert hooks.read_payload(io.BytesIO(b"[]")) == {}


def test_emit_is_ascii_and_truncates_to_the_protocol_limit():
    out = io.BytesIO()
    hooks.emit("Stop", "中文" * 3000, stream=out)
    event, context = _context(out.getvalue())
    assert event == "Stop" and len(context) == hooks.MAX_OUTPUT_CHARS


def test_hook_entry_point_is_packaged():
    from pathlib import Path

    assert 'mcs-hook = "mcs_mcp.hooks:main"' in Path("pyproject.toml").read_text(encoding="utf-8")
    assert sorted(hooks.EVENTS) == ["prompt", "session-start", "stop"]


def test_unknown_event_is_rejected():
    with pytest.raises(ValueError, match="unknown hook event"):
        hooks.run_hook("PreCompact", {}, db_path=":memory:")
