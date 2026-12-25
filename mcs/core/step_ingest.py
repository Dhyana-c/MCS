"""Four-stage pausable incremental ingest driven by an external host model."""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mcs.stores.graph_store import REALITY, uid

from . import provenance
from .ingest import EXTRACT, EXTRACT_RETRY, RESOLVE, ranges, validate
from .request_budget import TooLarge
from .resolution import candidate_rounds, pack_groups

EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "description": "Entities and meaningful shared organizations/concepts appearing in the source; reuse local id for the same entity.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Local ID within this chunk (e.g., a, b)."},
                    "name": {"type": "string", "description": "Entity name in the original source language."},
                    "description": {
                        "type": "string",
                        "description": "Brief identity qualifier (e.g., namesake disambiguation, organization affiliation).",
                    },
                    "quote": {"type": "string", "description": "Verbatim contiguous substring copied from material."},
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Explicit alternate names/abbreviations for this exact entity in the source (never names used for other entities).",
                    },
                },
                "required": ["id", "name", "quote"],
            },
        },
        "facts": {
            "type": "array",
            "description": "Independent propositions without an explicit occurrence time (including preferences, standing rules, constraints, and instructions as data); preserve negations, scope, and exceptions, referencing at least one entity.",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Fact statement with pronouns replaced by explicit entity names."},
                    "refs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Declared local entity IDs referenced by this fact.",
                    },
                    "quote": {
                        "type": "string",
                        "description": "Verbatim contiguous sentence span from material (never splice).",
                    },
                },
                "required": ["text", "refs", "quote"],
            },
        },
        "events": {
            "type": "array",
            "description": "Propositions with an explicit occurrence time; one entry per occurrence; never infer current state from past events.",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Concise event statement."},
                    "refs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Declared local entity IDs participating in this event.",
                    },
                    "quote": {
                        "type": "string",
                        "description": "Full verbatim event span (contiguous copy; no paraphrasing or summarizing).",
                    },
                    "time": {
                        "type": "string",
                        "description": "Time expression appearing verbatim and contiguously inside this event's quote.",
                    },
                    "date": {
                        "type": ["string", "null"],
                        "description": "YYYY, YYYY-MM, or YYYY-MM-DD when reliably anchored in source; otherwise null (never guess from publication date).",
                    },
                    "through": {
                        "type": ["string", "null"],
                        "description": "Inclusive end date for a range (same precision rule), or omit/null.",
                    },
                    "anchor": {"type": ["string", "null"], "description": "Optional temporal anchor note."},
                },
                "required": ["text", "refs", "quote", "time"],
            },
        },
    },
    "required": ["entities", "facts", "events"],
}

RESOLVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "object",
            "description": "Map each group item id to a candidate token from that group (e.g., k0). Omit any different or uncertain item; never pass raw E.../F... IDs.",
            "additionalProperties": {"type": "string"},
        }
    },
    "required": ["matches"],
}


def _validate_matches(response: dict[str, Any], allow: dict[str, dict[str, str]]) -> dict[str, str]:
    if not isinstance(response, dict) or set(response.keys()) - {"matches"}:
        raise ValueError("Expected JSON object with 'matches' only")
    matches = response.get("matches")
    if not isinstance(matches, dict):
        raise ValueError("Expected 'matches' object")
    selected: dict[str, str] = {}
    for gid, choice in matches.items():
        if gid not in allow:
            raise ValueError(f"Unknown group id: {gid!r}")
        if not isinstance(choice, str) or choice not in allow[gid]:
            raise ValueError(f"Invalid candidate token {choice!r} for group {gid!r}")
        selected[gid] = allow[gid][choice]
    return selected


@dataclass
class _ChunkSession:
    task_id: str
    session_id: str
    universe: str
    doc: str
    parts: list[str]
    manifest_record: Any
    original_id: str
    chunk_index: int = 0
    stage: str = "extract"
    step_id: str = ""
    attempts: int = 0
    stale_retries: int = 0
    data: dict[str, Any] | None = None
    entity_groups: list[dict[str, Any]] = field(default_factory=list)
    entity_allow: dict[str, dict[str, str]] = field(default_factory=dict)
    matched_entities: dict[str, str] = field(default_factory=dict)
    fact_groups: list[dict[str, Any]] = field(default_factory=list)
    fact_allow: dict[str, dict[str, str]] = field(default_factory=dict)
    resolution_plan: Any = None
    matched_facts: dict[str, str] = field(default_factory=dict)
    snapshot: dict[str, Any] = field(default_factory=dict)
    entity_snapshot: dict[str, Any] = field(default_factory=dict)
    fact_snapshot: dict[str, Any] = field(default_factory=dict)
    committed: list[dict[str, Any]] = field(default_factory=list)
    completed_steps: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_used: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def current_body(self) -> str:
        return self.parts[self.chunk_index]

    @property
    def current_pos(self) -> int:
        return sum(len(p) for p in self.parts[: self.chunk_index])

    @property
    def current_sha(self) -> str:
        return hashlib.sha256(self.current_body.encode()).hexdigest()


class IngestSessionManager:
    """Drive the shared Writer pipeline across extract/resolve_entities/resolve_facts/commit.

    Never holds ``Graph.lock`` or a SQLite write lock while waiting for host replies.
    Pending step state stays in memory so the SQLite schema and APP_ID remain untouched.
    """

    def __init__(
        self,
        graph: Any,
        *,
        chunk_chars: int = 2400,
        max_sessions: int = 64,
        idle_ttl_seconds: int = 1800,
        max_text_bytes: int = 200_000,
        max_extract_attempts: int = 2,
        max_stale_retries: int = 3,
        max_output_bytes: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.graph = graph
        self.chunk_chars = max(1, int(chunk_chars))
        self.max_sessions = max(1, int(max_sessions))
        self.idle_ttl_seconds = max(1, int(idle_ttl_seconds))
        self.max_text_bytes = max(256, int(max_text_bytes))
        self.max_extract_attempts = max(1, int(max_extract_attempts))
        self.max_stale_retries = max(1, int(max_stale_retries))
        self.max_output_bytes = int(max_output_bytes) if max_output_bytes is not None else None
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, _ChunkSession] = {}
        self._step_to_session: dict[str, str] = {}

    def _evict_locked(self, now: float) -> None:
        expired = [
            sid for sid, s in self._sessions.items() if now - s.last_used > self.idle_ttl_seconds
        ]
        for sid in expired:
            self._drop_session_locked(sid)

    def _drop_session_locked(self, sid: str) -> None:
        s = self._sessions.pop(sid, None)
        if s is None:
            return
        if s.step_id:
            self._step_to_session.pop(s.step_id, None)
        for step in s.completed_steps:
            self._step_to_session.pop(step, None)

    def _register_step(self, session: _ChunkSession) -> str:
        step_id = secrets.token_urlsafe(12)
        session.step_id = step_id
        with self._lock:
            self._step_to_session[step_id] = session.session_id
        return step_id

    def _finish_step(
        self, session: _ChunkSession, step_id: str, result: dict[str, Any]
    ) -> dict[str, Any]:
        with self._lock:
            session.completed_steps[step_id] = result
            # Keep replay cache bounded per session under the same lock used by eviction.
            while len(session.completed_steps) > 32:
                oldest = next(iter(session.completed_steps))
                session.completed_steps.pop(oldest, None)
                self._step_to_session.pop(oldest, None)
        return result

    def handle(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Handle either a new learn(text=...) call or a step reply (step_id, response)."""
        if getattr(self.graph, "readonly", False):
            return {"status": "rejected", "error": "[error] graph is opened in read-only mode"}

        now = self._clock()
        step_id = payload.get("step_id")
        if step_id is not None:
            if "text" in payload and payload["text"] is not None:
                return {
                    "status": "rejected",
                    "error": "[error] pass either text (new ingest) or step_id+response, not both",
                }
            response = payload.get("response")
            if not isinstance(response, dict):
                return {"status": "rejected", "error": "[error] response object is required"}
            with self._lock:
                self._evict_locked(now)
                sid = self._step_to_session.get(step_id)
                session = self._sessions.get(sid) if sid else None
            if session is None or session.task_id != task_id:
                return {
                    "status": "stale",
                    "error": "[error] unknown, expired, or cross-task step_id",
                }
            with session.lock:
                session.last_used = now
                if step_id in session.completed_steps:
                    return dict(session.completed_steps[step_id])
                if step_id != session.step_id:
                    return {
                        "status": "stale",
                        "error": f"[error] superseded step_id; expected {session.step_id!r}",
                    }
                return self._advance(session, step_id, response)

        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"status": "rejected", "error": "[error] text must be a non-empty string"}
        if len(text.encode("utf-8")) > self.max_text_bytes:
            return {
                "status": "rejected",
                "error": f"[error] text exceeds max_text_bytes ({self.max_text_bytes})",
            }
        return self._start(task_id, text, now)

    def _effective_chunk_chars(self) -> int:
        if self.max_output_bytes is None:
            return self.chunk_chars
        base = {
            "status": "pending",
            "task_id": "x" * 24,
            "step_id": "x" * 16,
            "action": "extract",
            "chunk_index": 999,
            "total_chunks": 999,
            "instructions": EXTRACT,
            "material": EXTRACT_RETRY,
            "schema": EXTRACT_SCHEMA,
            "retry_reason": "x" * 120,
        }
        overhead = len(json.dumps(base, ensure_ascii=False).encode("utf-8")) + 256
        room = self.max_output_bytes - overhead
        if room < 64:
            return 0
        # Account for worst-case 3-byte UTF-8 CJK chars + JSON escaping headroom.
        return max(16, min(self.chunk_chars, room // 4))

    def _start(self, task_id: str, text: str, now: float) -> dict[str, Any]:
        # Compute stable chunk layout without writing to SQLite before chunk 0 commits.
        universe = REALITY
        with self.graph.lock:
            probe = provenance.prepare_manifest(text, None, universe, None, [])
            old = self.graph.store.rows("SELECT lengths FROM originals WHERE id=?", probe.key)
            if old:
                pos = 0
                parts = []
                for length in json.loads(old[0][0]):
                    parts.append(text[pos : pos + length])
                    pos += length
            else:
                eff = self._effective_chunk_chars()
                if eff <= 0:
                    return {
                        "status": "rejected",
                        "task_id": task_id,
                        "error": (
                            f"[error] extract step exceeds max_output_bytes ({self.max_output_bytes}); "
                            "increase --max-output-bytes (recommended >= 8192 for learn)"
                        ),
                    }
                parts = list(ranges(text, eff))
            record = provenance.prepare_manifest(text, None, universe, None, parts)

        session = _ChunkSession(
            task_id=task_id,
            session_id=secrets.token_urlsafe(12),
            universe=universe,
            doc=record.doc,
            parts=parts,
            manifest_record=record,
            original_id=record.key,
            last_used=now,
        )
        with self._lock:
            self._evict_locked(now)
            while len(self._sessions) >= self.max_sessions:
                oldest = min(self._sessions.values(), key=lambda s: s.last_used)
                self._drop_session_locked(oldest.session_id)
            self._sessions[session.session_id] = session

        return self._begin_chunk(session)

    def _begin_chunk(self, session: _ChunkSession, *, cleanup_on_done: bool = True) -> dict[str, Any]:
        """Skip already-committed chunks; otherwise issue an extract step."""
        while session.chunk_index < len(session.parts):
            sha = session.current_sha
            with self.graph.lock:
                existing = self.graph.store.rows(
                    """SELECT id,hash,EXISTS(SELECT 1 FROM unextracted WHERE source=documents.id)
                    FROM documents WHERE universe=? AND doc=? AND chunk=?""",
                    session.universe,
                    session.doc,
                    str(session.chunk_index),
                )
            if existing:
                if existing[0][1] != sha:
                    self._cleanup_session(session.session_id)
                    return {
                        "status": "rejected",
                        "error": "[error] Changed chunk requires a new document version",
                    }
                if not existing[0][2]:
                    session.committed.append({"source": existing[0][0], "duplicate": True})
                    session.chunk_index += 1
                    continue
            break

        if session.chunk_index >= len(session.parts):
            result = self._final_summary(session)
            if cleanup_on_done:
                self._cleanup_session(session.session_id)
            return result

        session.stage = "extract"
        session.attempts = 0
        session.stale_retries = 0
        session.data = None
        session.entity_groups = []
        session.entity_allow = {}
        session.matched_entities = {}
        session.fact_groups = []
        session.fact_allow = {}
        session.matched_facts = {}
        session.snapshot = {}
        session.entity_snapshot = {}
        session.fact_snapshot = {}
        return self._extract_prompt(session, retry_error=None)

    def _extract_prompt(self, session: _ChunkSession, retry_error: str | None) -> dict[str, Any]:
        step_id = self._register_step(session)
        body = session.current_body
        prompt = EXTRACT_RETRY + body if retry_error else body
        out: dict[str, Any] = {
            "status": "pending",
            "task_id": session.task_id,
            "step_id": step_id,
            "action": "extract",
            "chunk_index": session.chunk_index,
            "total_chunks": len(session.parts),
            "instructions": EXTRACT,
            "material": prompt,
            "schema": EXTRACT_SCHEMA,
        }
        if retry_error:
            out["retry_reason"] = retry_error
        return out

    def _issue_resolve_entities(
        self, session: _ChunkSession, *, stale: bool = False
    ) -> dict[str, Any]:
        return self._start_resolution(session, "resolve_entities", session.entity_groups, stale)

    def _issue_resolve_facts(
        self, session: _ChunkSession, *, stale: bool = False
    ) -> dict[str, Any]:
        return self._start_resolution(session, "resolve_facts", session.fact_groups, stale)

    def _resolution_envelope(self, session, request, step_id, stale=False):
        return {
            "status": "stale" if stale else "pending",
            "task_id": session.task_id,
            "step_id": step_id,
            "action": session.stage,
            "chunk_index": session.chunk_index,
            "total_chunks": len(session.parts),
            "instructions": RESOLVE,
            "material": request,
            "schema": RESOLVE_SCHEMA,
        }

    def _send_resolution(self, session, batch, stale=False):
        request, allow = pack_groups(batch)
        if session.stage == "resolve_entities":
            session.entity_allow = allow
        else:
            session.fact_allow = allow
        return self._resolution_envelope(session, request, self._register_step(session), stale)

    def _start_resolution(self, session, stage, groups, stale):
        session.stage = stage

        def fits(batch):
            if self.max_output_bytes is None:
                return True
            request, _ = pack_groups(batch)
            envelope = self._resolution_envelope(session, request, "x" * 16)
            return (
                len(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))
                <= self.max_output_bytes
            )

        session.resolution_plan = candidate_rounds(groups, fits=fits)
        try:
            return self._send_resolution(session, next(session.resolution_plan), stale)
        except TooLarge as exc:
            return self._resolution_error(session, exc)
        except StopIteration:
            # A stale refresh may find no surviving candidates. The same tool
            # protocol still asks for an empty match response before commit.
            session.resolution_plan = None
            return self._send_resolution(session, [], stale)

    def _resolution_error(self, session, exc):
        self._cleanup_session(session.session_id)
        return {"status": "rejected", "task_id": session.task_id, "error": f"[error] {exc}"}

    def _continue_resolution(self, session, step_id, matched):
        if session.resolution_plan is None:
            return matched, None
        try:
            batch = session.resolution_plan.send(matched)
        except StopIteration as done:
            session.resolution_plan = None
            return done.value, None
        except TooLarge as exc:
            return None, self._resolution_error(session, exc)
        return None, self._finish_step(session, step_id, self._send_resolution(session, batch))

    def _advance(
        self, session: _ChunkSession, step_id: str, response: dict[str, Any]
    ) -> dict[str, Any]:
        if session.stage == "extract":
            session.attempts += 1
            try:
                validate(session.current_body, response)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
                if session.attempts < self.max_extract_attempts:
                    retry_msg = self._extract_prompt(session, retry_error=str(exc))
                    return self._finish_step(session, step_id, retry_msg)
                self._cleanup_session(session.session_id)
                return {
                    "status": "rejected",
                    "task_id": session.task_id,
                    "error": f"[error] extract failed validation: {exc}",
                }
            session.data = response
            with self.graph.lock:
                session.entity_groups, obs_e = self.graph.writer.entity_groups(
                    session.data, session.universe, return_observed=True
                )
                session.entity_snapshot = self.graph.writer.entity_snapshot(
                    session.entity_groups, obs_e
                )
                session.fact_snapshot = {}
                session.snapshot = dict(session.entity_snapshot)
            if session.entity_groups:
                out = self._issue_resolve_entities(session)
                return self._finish_step(session, step_id, out)
            session.matched_entities = {}
            return self._enter_fact_stage(session, step_id)

        if session.stage == "resolve_entities":
            try:
                matched = _validate_matches(response, session.entity_allow)
            except ValueError as exc:
                return {
                    "status": "rejected",
                    "task_id": session.task_id,
                    "step_id": step_id,
                    "action": "resolve_entities",
                    "error": f"[error] invalid entity resolution: {exc}",
                }
            matched, next_step = self._continue_resolution(session, step_id, matched)
            if next_step is not None:
                return next_step
            # Immediately detect entity changes made while waiting for resolve_entities
            # instead of overwriting the frozen baseline snapshot.
            with self.graph.lock:
                problem, _ = self.graph.writer.check_pre_commit(
                    self.graph.store.db,
                    session.universe,
                    session.doc,
                    str(session.chunk_index),
                    session.current_sha,
                    session.data,
                    matched,
                    session.entity_groups,
                    [],
                    session.entity_snapshot,
                    check_facts=False,
                )
            if problem == "stale_entities":
                return self._retry_stale(session, step_id, "stale_entities")
            session.matched_entities = matched
            return self._enter_fact_stage(session, step_id)

        if session.stage == "resolve_facts":
            try:
                matched_facts = _validate_matches(response, session.fact_allow)
            except ValueError as exc:
                return {
                    "status": "rejected",
                    "task_id": session.task_id,
                    "step_id": step_id,
                    "action": "resolve_facts",
                    "error": f"[error] invalid fact resolution: {exc}",
                }
            matched_facts, next_step = self._continue_resolution(session, step_id, matched_facts)
            if next_step is not None:
                return next_step
            session.matched_facts = matched_facts
            return self._try_commit(session, step_id)

        return {"status": "rejected", "error": f"[error] unexpected stage {session.stage!r}"}

    def _enter_fact_stage(self, session: _ChunkSession, step_id: str) -> dict[str, Any]:
        with self.graph.lock:
            session.fact_groups, obs_f = self.graph.writer.fact_groups(
                session.data, session.universe, session.matched_entities, return_observed=True
            )
            # Freeze facts separately; NEVER overwrite the frozen entity_snapshot from resolve_entities.
            session.fact_snapshot = self.graph.writer.fact_snapshot(session.fact_groups, obs_f)
            session.snapshot = {**session.entity_snapshot, **session.fact_snapshot}
        if session.fact_groups:
            out = self._issue_resolve_facts(session)
            return self._finish_step(session, step_id, out)
        session.matched_facts = {}
        return self._try_commit(session, step_id)

    def _retry_stale(self, session: _ChunkSession, step_id: str, stale_kind: str) -> dict[str, Any]:
        session.stale_retries += 1
        if session.stale_retries > self.max_stale_retries:
            self._cleanup_session(session.session_id)
            return {
                "status": "rejected",
                "task_id": session.task_id,
                "error": "[error] exceeded stale retry limit during concurrent writes",
            }
        with self.graph.lock:
            if stale_kind == "stale_entities":
                session.entity_groups, obs_e = self.graph.writer.entity_groups(
                    session.data, session.universe, return_observed=True
                )
                session.matched_entities = {}
                session.fact_groups = []
                session.matched_facts = {}
                session.entity_snapshot = self.graph.writer.entity_snapshot(
                    session.entity_groups, obs_e
                )
                session.fact_snapshot = {}
                session.snapshot = dict(session.entity_snapshot)
                out = self._issue_resolve_entities(session, stale=True)
            else:
                session.fact_groups, obs_f = self.graph.writer.fact_groups(
                    session.data, session.universe, session.matched_entities, return_observed=True
                )
                session.matched_facts = {}
                session.fact_snapshot = self.graph.writer.fact_snapshot(session.fact_groups, obs_f)
                session.snapshot = {**session.entity_snapshot, **session.fact_snapshot}
                out = self._issue_resolve_facts(session, stale=True)
        return self._finish_step(session, step_id, out)

    def _try_commit(self, session: _ChunkSession, step_id: str) -> dict[str, Any]:
        body = session.current_body
        sha = session.current_sha
        chunk = str(session.chunk_index)
        location = (session.original_id, session.current_pos)
        try:
            with self.graph.lock:
                # Compute dense phantom candidates inside graph.lock (prevents Index._sync race)
                # but OUTSIDE the SQLite write transaction (no HTTP while holding BEGIN IMMEDIATE).
                precomputed_dense = None
                if self.graph.index.encoder:
                    ents = session.data["entities"]
                    raw_dense = self.graph.index.candidates(
                        [i["name"] + " " + i["quote"] for i in ents],
                        session.universe,
                        "entity",
                        None,
                        min_score=0.65,
                    )
                    precomputed_dense = {
                        i["id"]: sim for i, sim in zip(ents, raw_dense, strict=True)
                    }
                with self.graph.store.write() as db:
                    problem, existing_id = self.graph.writer.check_pre_commit(
                        db,
                        session.universe,
                        session.doc,
                        chunk,
                        sha,
                        session.data,
                        session.matched_entities,
                        session.entity_groups,
                        session.fact_groups,
                        session.snapshot,
                        precomputed_dense=precomputed_dense,
                    )
                    if problem == "duplicate":
                        commit_res: dict[str, Any] = {"source": existing_id, "duplicate": True}
                    elif problem in ("stale_entities", "stale_facts"):
                        commit_res = {"_stale": problem}
                    else:
                        source = existing_id or uid("S")
                        commit_res = self.graph.writer._commit_tx(
                            db,
                            existing_id,
                            source,
                            session.universe,
                            session.doc,
                            chunk,
                            sha,
                            body,
                            session.data,
                            session.matched_entities,
                            session.matched_facts,
                            location=location,
                            manifest_record=(
                                session.manifest_record if session.chunk_index == 0 else None
                            ),
                        )
        except Exception as exc:
            self._cleanup_session(session.session_id)
            return {
                "status": "rejected",
                "task_id": session.task_id,
                "error": f"[error] commit failed: {exc}",
            }

        stale_kind = commit_res.get("_stale")
        if stale_kind:
            return self._retry_stale(session, step_id, stale_kind)

        session.committed.append(commit_res)
        session.chunk_index += 1
        if session.chunk_index < len(session.parts):
            nxt = self._begin_chunk(session, cleanup_on_done=False)
            if nxt.get("status") == "pending":
                nxt["committed_chunks"] = len(session.committed)
                return self._finish_step(session, step_id, nxt)
            self._finish_step(session, step_id, nxt)
            if nxt.get("status") in {"committed", "duplicate"}:
                session.stage = "done"
                session.step_id = ""
            return nxt

        final = self._final_summary(session)
        self._finish_step(session, step_id, final)
        # Keep the last completed step id valid briefly for idempotent replay; drop pending state.
        session.stage = "done"
        session.step_id = ""
        return final

    def _final_summary(self, session: _ChunkSession) -> dict[str, Any]:
        all_dup = bool(session.committed) and all(c.get("duplicate") for c in session.committed)
        sources = [c["source"] for c in session.committed]
        entities = {}
        facts = []
        events = []
        pending = 0
        for c in session.committed:
            entities.update(c.get("entities", {}))
            facts.extend(c.get("facts", []))
            events.extend(c.get("events", []))
            pending += c.get("pending", 0)
        return {
            "status": "duplicate" if all_dup else "committed",
            "task_id": session.task_id,
            "doc": session.doc,
            "sources": sources,
            "committed_chunks": len(session.committed),
            "total_chunks": len(session.parts),
            "entities": list(dict.fromkeys(entities.values())),
            "facts": facts,
            "events": events,
            "pending": pending,
        }

    def _cleanup_session(self, sid: str) -> None:
        with self._lock:
            self._drop_session_locked(sid)

    def close_all(self) -> None:
        with self._lock:
            self._sessions.clear()
            self._step_to_session.clear()
