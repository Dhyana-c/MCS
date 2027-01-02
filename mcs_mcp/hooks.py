"""Host hook entry point: session briefing, optional prompt recall and zero-LLM capture.

Claude Code and Codex run ``mcs-hook <event> --db <path>`` and feed the hook payload to stdin as
JSON. The hook never blocks its host: any failure exits 0 silently. No model is involved, so the
hooks add no API cost and need no key.

Events: ``session-start`` injects a short briefing of the project memory, ``stop`` stores the
assistant's final text as a raw note, and ``prompt`` (opt-in ``--recall``) injects the notes most
related to the incoming prompt.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs_agent import retrieval

EVENTS = {"session-start": "SessionStart", "prompt": "UserPromptSubmit", "stop": "Stop"}
MIN_NOTE_CHARS = 40
DEFAULT_MAX_CHARS = 1500
# Hosts cap ``additionalContext`` at 10,000 characters; stay well below that.
MAX_OUTPUT_CHARS = 4000


def read_payload(stream: Any = None) -> dict[str, Any]:
    """Parse the hook payload from ``stream`` (default stdin); never raise on bad input."""
    raw = (stream if stream is not None else sys.stdin.buffer).read()
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def run_hook(
    event: str,
    payload: dict[str, Any],
    *,
    db_path: str,
    capture: bool = True,
    recall: bool = False,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str | None:
    """Return the context to inject, or ``None``; this is the testable core of the hook."""
    if event not in EVENTS:
        raise ValueError(f"unknown hook event {event!r}; choose from {sorted(EVENTS)}")
    if event == "prompt" and not recall:
        return None
    if event == "stop":
        if not capture or payload.get("stop_hook_active"):
            return None
        note = retrieval.clean_capture(
            str(payload.get("last_assistant_message") or ""), min_chars=MIN_NOTE_CHARS
        )
        if note is None:
            return None
        # Only a real capture may create the database; read-only events never do.
        graph = Graph(db_path, llm=None, budget=RequestBudget(strict=False))
        try:
            retrieval.capture(graph, note, session=payload.get("session_id"))
        finally:
            graph.shutdown()
        return None
    if not os.path.isfile(db_path):
        return None
    graph = Graph(db_path, llm=None, readonly=True, budget=RequestBudget(strict=False))
    try:
        if event == "prompt":
            return retrieval.prompt_context(
                graph, str(payload.get("prompt") or ""), max_chars=max_chars
            )
        # A resumed or compacted session sees its own earlier notes first.
        return retrieval.briefing(
            graph, max_chars=max_chars, capture=capture, session=payload.get("session_id")
        )
    finally:
        graph.shutdown()


def emit(event_name: str, text: str, stream: Any = None) -> None:
    """Write the context as hook protocol JSON; ASCII-only so Windows code pages cannot break it."""
    output = {
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": text[:MAX_OUTPUT_CHARS],
        }
    }
    (stream if stream is not None else sys.stdout.buffer).write(
        json.dumps(output, ensure_ascii=True).encode("ascii")
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mcs-hook", description="MCS memory hooks for Claude Code and Codex (zero LLM)."
    )
    parser.add_argument("event", choices=sorted(EVENTS), help="Hook event to handle.")
    parser.add_argument("--db", required=True, help="SQLite memory database (same as the MCP server).")
    parser.add_argument(
        "--no-capture",
        dest="capture",
        action="store_false",
        help="Do not store the assistant's final text at session-stop.",
    )
    parser.add_argument(
        "--recall",
        action="store_true",
        help="Also inject notes related to each prompt (UserPromptSubmit).",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_MAX_CHARS,
        help=f"Character budget for injected context (default {DEFAULT_MAX_CHARS}).",
    )
    args = parser.parse_args(argv)
    try:
        text = run_hook(
            args.event,
            read_payload(),
            db_path=args.db,
            capture=args.capture,
            recall=args.recall,
            max_chars=args.max_chars,
        )
    except Exception:
        return 0  # Fail-open: a memory helper must never break the host session.
    if text:
        emit(EVENTS[args.event], text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
