"""Task-scoped, model-free execution layer for host-driven MCP and agent callers."""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from mcs_agent.attention import Attention, terms
from mcs_agent.focus import QueryState
from mcs_agent.graph_tools import (
    DEFAULT_NATIVE_READ_TOOLS,
    HOST_FOCUS_DESCRIPTIONS,
    HOST_PARAM_DESCRIPTIONS,
    build_native_tools,
    enforce_tool_permission,
    validate_tool_args,
)
from mcs_agent.tools import ToolsetConfig
from mcs_agent.trace import ToolCallTrace

DEFAULT_MAX_OUTPUT_BYTES = 16000
MIN_OUTPUT_BYTES = 1024
# Every name ``build_native_tools`` can ever expose; used to tell a hidden tool from an unknown one.
KNOWN_HOST_TOOLS: frozenset[str] = frozenset({*DEFAULT_NATIVE_READ_TOOLS, "restore", "learn", "revise"})


def _json_bytes(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


class _TaskAgentAdapter:
    """Minimal collaborator satisfying QueryState.execute without an LLM backend."""

    def __init__(self, memory: Any, schemas: list[dict[str, Any]], dispatch: dict[str, Any]):
        self.memory = memory
        self.schemas = schemas
        self.dispatch = dispatch

    def _dispatch(self, tool_call: dict[str, Any]) -> tuple[str, ToolCallTrace | None]:
        fn = tool_call.get("function", {})
        name = fn.get("name", "")
        raw_args = fn.get("arguments", "{}")
        summary = (
            raw_args[:200]
            if isinstance(raw_args, str)
            else json.dumps(raw_args, ensure_ascii=False)[:200]
        )
        t0 = time.perf_counter()
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        except json.JSONDecodeError:
            err = "Tool arguments are not valid JSON"
            return f"[error] {err}", ToolCallTrace(name, summary, err, 0.0, err)
        entry = self.dispatch.get(name)
        if entry is None:
            err = f"Unknown tool: {name}"
            return f"[error] {err}", ToolCallTrace(name, summary, err, 0.0, err)
        handler, params = entry
        try:
            merged = {**args, **params} if isinstance(args, dict) else args
            out = handler(self.memory, merged)
            latency = (time.perf_counter() - t0) * 1000
            err_flag = out if isinstance(out, str) and out.startswith("[error]") else None
            return str(out), ToolCallTrace(
                name, summary, str(out)[:200], latency, err_flag
            )
        except Exception as exc:
            latency = (time.perf_counter() - t0) * 1000
            err = f"{type(exc).__name__}: {exc}"
            return f"[error] {err}", ToolCallTrace(name, summary, err, latency, err)


@dataclass
class _TaskEntry:
    task_id: str
    state: QueryState
    last_used: float
    lock: threading.Lock = field(default_factory=threading.Lock)


class HostSessionManager:
    """Manage isolated, bounded, model-free query tasks over a single Graph."""

    def __init__(
        self,
        graph: Any,
        *,
        allow_learn: bool = False,
        allow_revise: bool = False,
        tools: ToolsetConfig | None = None,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        max_tasks: int = 64,
        idle_ttl_seconds: int = 1800,
        learn_driver: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_output_bytes < MIN_OUTPUT_BYTES:
            raise ValueError(f"max_output_bytes must be >= {MIN_OUTPUT_BYTES}")
        if max_tasks < 1:
            raise ValueError("max_tasks must be >= 1")
        if idle_ttl_seconds < 1:
            raise ValueError("idle_ttl_seconds must be >= 1")
        if tools is not None and tools.enabled is not None:
            # Fail fast on a typo instead of silently exposing a smaller tool set.
            unknown = [n for n in tools.enabled if n not in KNOWN_HOST_TOOLS]
            if unknown:
                raise ValueError(f"unknown host tool(s): {', '.join(unknown)}")

        self.graph = graph
        self.allow_learn = bool(allow_learn)
        self.allow_revise = bool(allow_revise)
        self.max_output_bytes = int(max_output_bytes)
        self.max_tasks = int(max_tasks)
        self.idle_ttl_seconds = int(idle_ttl_seconds)
        self._learn_driver = learn_driver
        self._clock = clock
        self._lock = threading.Lock()
        self._tasks: dict[str, _TaskEntry] = {}

        specs, schemas, dispatch = build_native_tools(
            allow_learn=self.allow_learn,
            allow_revise=self.allow_revise,
            tools=tools,
            include_restore=True,
            include_focus_controls=True,
            allow_restore_group=True,
            learn_handler=(
                (lambda m, a: "[error] host-native learn requires step driver")
                if self.allow_learn
                else None
            ),
        )
        self._base_specs = specs
        self._agent_schemas = schemas
        self._agent_dispatch = dispatch
        self._adapter = _TaskAgentAdapter(graph, schemas, dispatch)

        # Expose transport-level task_id on every tool schema; step fields are added by P3.
        self.tool_specs: dict[str, dict[str, Any]] = {}
        for name, spec in specs.items():
            schema = deepcopy(spec.schema)
            props = schema["function"]["parameters"].setdefault("properties", {})
            for param_name, desc in HOST_PARAM_DESCRIPTIONS.get(name, {}).items():
                if param_name in props:
                    props[param_name]["description"] = desc
            for param_name, desc in HOST_FOCUS_DESCRIPTIONS.items():
                if param_name in props:
                    props[param_name]["description"] = desc
            props["task_id"] = {
                "type": "string",
                "description": (
                    "Optional task handle returned by an earlier call in this connection. "
                    "Omit to start a new isolated task."
                ),
            }
            if name == "learn" and self._learn_driver is not None:
                schema["function"]["parameters"]["required"] = []
                schema["function"]["description"] = (
                    "Host-driven four-stage incremental ingest: on the first call pass only text to get the extraction step; "
                    "on continuation calls omit text and pass task_id, step_id, and response to progress through "
                    "extract -> optional resolve_entities -> optional resolve_facts -> auto-commit. "
                    "Never store secrets/credentials or dump full raw chat logs; omit uncertain candidate matches to preserve distinct identities."
                )
                props.update(
                    {
                        "step_id": {
                            "type": "string",
                            "description": "Step token returned by the previous learn call (required when continuing; do not combine with text).",
                        },
                        "response": {
                            "type": "object",
                            "description": "Structured payload matching the schema returned by the previous step (extract: entities/facts/events; resolve_*: matches using k0/k1 tokens only).",
                        },
                    }
                )
            elif name == "revise":
                schema["function"]["description"] = (
                    "Propose a correction backed by read_source evidence from this task (saved as pending only; never self-approved). "
                    "correct fact: text (+ full entities if changing endpoints); event: time/date; merge: other; split: name and sources. "
                    "After submitting, tell the user to approve or reject via `mcs revisions approve/reject`."
                )
            self.tool_specs[name] = schema

    def _evict_expired_locked(self, now: float) -> None:
        expired = [
            tid
            for tid, entry in self._tasks.items()
            if now - entry.last_used > self.idle_ttl_seconds
        ]
        for tid in expired:
            self._tasks.pop(tid, None)

    def _get_or_create_task(self, task_id: str | None) -> tuple[_TaskEntry | None, str | None]:
        now = self._clock()
        with self._lock:
            self._evict_expired_locked(now)
            if task_id is None or task_id == "":
                while len(self._tasks) >= self.max_tasks:
                    oldest = min(self._tasks.values(), key=lambda e: e.last_used)
                    self._tasks.pop(oldest.task_id, None)
                new_id = secrets.token_urlsafe(18)
                entry = _TaskEntry(
                    task_id=new_id,
                    state=QueryState(attention=Attention(), guidance=False),
                    last_used=now,
                )
                self._tasks[new_id] = entry
                return entry, None
            if not isinstance(task_id, str):
                return None, "[error] task_id must be a string"
            entry = self._tasks.get(task_id)
            if entry is None:
                return None, "[error] unknown or expired task_id; omit task_id to start a new task"
            entry.last_used = now
            return entry, None

    def close_task(self, task_id: str) -> bool:
        with self._lock:
            return self._tasks.pop(task_id, None) is not None

    def close_all(self) -> None:
        with self._lock:
            self._tasks.clear()

    def active_task_count(self) -> int:
        with self._lock:
            self._evict_expired_locked(self._clock())
            return len(self._tasks)

    def _navigation_payload(self, state: QueryState, nav: dict[str, Any] | None) -> dict[str, Any] | None:
        if not nav:
            return None
        seen = {
            r.navigation["group"]
            for r in state.records.values()
            if r.navigation and r.navigation["ref"] == nav["ref"]
        }
        remaining = next((i for i in range(1, nav["groups"] + 1) if i not in seen), None)
        return {
            **nav,
            "next_restore": {"ref": nav["ref"], "group": remaining} if remaining else None,
        }

    def _search_state(self, rec: Any) -> tuple[str, str | None]:
        """Tell hosts apart: hits, no match, or a database that holds no documents yet."""
        if rec.ids():
            return "found", None
        stats = getattr(self.graph, "graph_stats", None)
        if callable(stats):
            try:
                if not stats():
                    return (
                        "empty_graph",
                        "The memory database has no documents yet, so there is nothing to search. "
                        "Ingest sources first.",
                    )
            except Exception:
                pass  # Diagnostic only; the search result itself is still returned.
        return (
            "none",
            "No records matched. Try different keywords or fewer filters; "
            "repeating the same query returns the same result.",
        )

    def call_tool(self, name: str, raw_args: Any = None) -> dict[str, Any]:
        """Execute one tool call in an isolated task and return a bounded JSON envelope."""
        if name not in self._base_specs:
            # Check whether it is a disabled write tool, a hidden tool, or truly unknown.
            if name == "learn" and not self.allow_learn:
                return {"status": "error", "error": "[error] learn is disabled in read-only mode"}
            if name == "revise" and not self.allow_revise:
                return {"status": "error", "error": "[error] revise is disabled in this mode"}
            if name in KNOWN_HOST_TOOLS:
                return {
                    "status": "error",
                    "error": f"[error] {name} is not exposed by this server's tool set",
                }
            return {"status": "error", "error": f"[error] unknown tool: {name}"}

        spec = self._base_specs[name]
        perm_err = enforce_tool_permission(
            spec, allow_learn=self.allow_learn, allow_revise=self.allow_revise
        )
        if perm_err:
            return {"status": "error", "error": perm_err}

        if raw_args is None:
            args = {}
        elif isinstance(raw_args, dict):
            args = dict(raw_args)
        else:
            return {"status": "error", "error": f"[error] {name}: arguments must be a JSON object"}

        # Transport-only handle is validated and stripped before tool schema validation.
        if "task_id" in args:
            raw_tid = args.pop("task_id")
            if not isinstance(raw_tid, str) or not raw_tid.strip():
                return {"status": "error", "error": "[error] task_id must be a non-empty string"}
            task_id: str | None = raw_tid
        else:
            task_id = None

        # P3 step-based learn: validate strictly against exposed tool_specs BEFORE allocating a task.
        if name == "learn":
            if self._learn_driver is None:
                return {"status": "error", "error": "[error] host-native learn driver is not configured"}
            val_err = validate_tool_args("learn", self.tool_specs["learn"], args)
            if val_err:
                return {"status": "error", "error": val_err}
            step_id = args.pop("step_id", None)
            response = args.pop("response", None)
            has_text = "text" in args
            if step_id is not None or response is not None:
                if has_text:
                    return {
                        "status": "error",
                        "error": "[error] learn: do not pass text together with step_id or response",
                    }
                if not isinstance(step_id, str) or not step_id.strip() or not isinstance(response, dict):
                    return {
                        "status": "error",
                        "error": "[error] learn continuation requires non-empty step_id string and response object",
                    }
            elif not has_text or not str(args["text"]).strip():
                return {
                    "status": "error",
                    "error": "[error] learn requires non-empty text (or step_id + response to continue)",
                }
            entry, task_err = self._get_or_create_task(task_id)
            if task_err or entry is None:
                return {"status": "error", "error": task_err or "[error] invalid task"}
            payload = dict(args)
            if step_id is not None:
                payload["step_id"] = step_id
                payload["response"] = response
            with entry.lock:
                entry.last_used = self._clock()
                result = self._learn_driver(entry.task_id, payload)
                if result.get("status") in {"committed", "duplicate"}:
                    entry.state.cache.clear()
                result.setdefault("task_id", entry.task_id)
                if _json_bytes(result) > self.max_output_bytes:
                    return {
                        "status": "error",
                        "task_id": entry.task_id,
                        "error": (
                            f"[error] learn response exceeds max_output_bytes "
                            f"({self.max_output_bytes} bytes); increase --max-output-bytes"
                        ),
                    }
                return result

        # Strictly validate against exposed MCP schema BEFORE allocating a task.
        val_err = validate_tool_args(name, spec.schema, args)
        if val_err:
            return {"status": "error", "error": val_err}

        entry, task_err = self._get_or_create_task(task_id)
        if task_err or entry is None:
            return {"status": "error", "error": task_err or "[error] invalid task"}

        with entry.lock:
            entry.last_used = self._clock()
            state = entry.state
            if (
                name == "search"
                and not state.attention.question
                and isinstance(args.get("query"), str)
                and args["query"].strip()
            ):
                state.attention.question = args["query"]
                state.attention.keywords = terms(args["query"])
            # Each MCP response completes a request/response cycle; reset incoming so
            # consecutive associate or restore(group=...) calls are permitted.
            state.incoming = None
            traces: list[ToolCallTrace] = []
            call = {
                "id": f"mcp-{len(state.records) + 1}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
            state.execute(self._adapter, call, traces)
            ref = state.recent[-1]
            rec = state.records[ref]
            text = rec.text

            if text.startswith("[error]"):
                return {
                    "status": "error",
                    "task_id": entry.task_id,
                    "ref": ref,
                    "tool": name,
                    "error": text,
                }

            status = "ok"
            note = None
            if name == "revise" and re.fullmatch(r"M[0-9a-f]{32}", text):
                rows = self.graph.store.rows("SELECT status FROM revisions WHERE id=?", text)
                rev_status = rows[0][0] if rows else "pending"
                status = rev_status
                if rev_status == "pending":
                    note = (
                        "Revision proposal saved as pending. Host-native mode cannot self-approve; "
                        f"review it with `mcs revisions approve {text}` or `mcs revisions reject {text}`."
                    )
                else:
                    note = f"Matching revision {text} already exists with status {rev_status!r}."

            envelope: dict[str, Any] = {
                "status": status,
                "task_id": entry.task_id,
                "ref": ref,
                "tool": name,
                "content": text,
            }
            if note:
                envelope["note"] = note
            if name == "search":
                envelope["state"], search_note = self._search_state(rec)
                if search_note:
                    envelope["note"] = search_note
            nav = self._navigation_payload(state, rec.navigation)
            if nav:
                envelope["navigation"] = nav

            if _json_bytes(envelope) > self.max_output_bytes:
                if rec.atomic and rec.observation and len(rec.observation.neighborhood) >= 3:
                    skeleton = dict(envelope, content="", navigation={
                        "ref": ref,
                        "group": 1,
                        "groups": 999,
                        "instruction": "Current group only. If more context is needed, call restore using next_restore; repeating associate restarts from group 1.",
                        "next_restore": {"ref": ref, "group": 2},
                    })
                    overhead = _json_bytes(skeleton) + 64
                    budget = max(256, self.max_output_bytes - overhead)
                    keywords = terms(state.attention.question) | terms(
                        state.queries.get(rec.focus, "")
                    )
                    if rec.split(ref, budget, keywords):
                        envelope["content"] = rec.text
                        envelope["navigation"] = self._navigation_payload(state, rec.navigation)
                        if _json_bytes(envelope) > self.max_output_bytes:
                            return {
                                "status": "error",
                                "task_id": entry.task_id,
                                "ref": ref,
                                "tool": name,
                                "error": (
                                    f"[error] indivisible record exceeds max_output_bytes "
                                    f"({self.max_output_bytes}); increase --max-output-bytes"
                                ),
                            }
                        return envelope
                return {
                    "status": "error",
                    "task_id": entry.task_id,
                    "ref": ref,
                    "tool": name,
                    "error": (
                        f"[error] output exceeds max_output_bytes ({self.max_output_bytes} bytes); "
                        "narrow scope/limit or increase --max-output-bytes"
                    ),
                }

            return envelope
