"""Evaluate MCS, RAG, and Full-Context on BEAM conversations with rubric judging."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from bench.beam.adapter import BeamDialogueAdapter
from bench.beam.speaker_bind import SPEAKER_BIND, bind_speakers
from bench.multihop_rag.full_eval import CachedMeter, CappedModel
from bench.multihop_rag.official_probe import code_fingerprint, run_lock
from bench.stress.growth import audit
from mcs import Embedding, RequestBudget
from mcs.core.checkpoint import read, write
from mcs.core.graph import CHECK, Graph
from mcs.core.ingest import EXTRACT, RESOLVE, ranges
from mcs.core.llms import bounded_chat
from mcs.core.request_budget import BudgetError, TooLarge, request_scope
from mcs.core.supplement import REPAIR
from mcs_agent.answerer import AnswerResult
from mcs_agent.focus import fit_final_payload
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import ToolsetConfig

_BAD_TERMINATIONS = frozenset({"budget", "error", "truncated", "shutting_down"})


DEFAULT_DATA_DIR = Path("bench/beam/data")
TIER_FILES = {
    "100K": "100K-00000-of-00001.parquet",
    "500K": "500K-00000-of-00001.parquet",
    "1M": "1M-00000-of-00001.parquet",
}

DEFAULT_SPEAKERS = {
    "User": (
        "Canonical dialogue speaker in this conversation (the human user across all turns). "
        "Match mentions of this speaker even when per-turn descriptions differ; never merge "
        "code classes, database models, end users, or other people."
    ),
    "Assistant": (
        "Canonical dialogue speaker in this conversation (the AI assistant across all turns). "
        "Match mentions of this speaker even when per-turn descriptions differ; never merge "
        "software components, hired assistants, or other people."
    ),
}

RAG_SYSTEM = (
    "You are answering a question about a long prior conversation between a User and an Assistant. "
    "Use ONLY the retrieved conversation excerpts below. "
    "If the excerpts do not contain enough evidence to answer, say clearly that the provided conversation history does not contain that information. "
    "When statements conflict across turns, point out the contradiction explicitly. "
    "Follow any formatting instructions, preferences, or constraints mentioned in the excerpts or question."
)

FC_SYSTEM = (
    "You are answering a question about a long prior conversation between a User and an Assistant. "
    "Use ONLY the conversation history provided. "
    "If the history does not contain enough evidence to answer, say clearly that the conversation history does not contain that information. "
    "When statements conflict across turns, point out the contradiction explicitly. "
    "Follow any formatting instructions, preferences, or constraints mentioned in the history or question."
)

BEAM_JUDGE_SYSTEM = (
    "You are a strict, blinded evaluator scoring anonymized candidate answers on the BEAM long-term memory benchmark.\n"
    "Inputs include the question, its memory ability category, reference details, and the official rubric criteria.\n"
    "Candidates are labeled with shuffled letters (e.g., A, B, C). Score EACH candidate independently against the rubric and reference:\n"
    '- "PASS" (score 1.0): satisfies the rubric and matches the key factual/behavioral requirements.\n'
    '- "PARTIAL" (score 0.5): captures part of the requirement or hedges/omits a secondary required element.\n'
    '- "FAIL" (score 0.0): contradicts the reference, misses the core requirement, fails to abstain when required, or violates the rubric.\n'
    "For abstention questions, PASS requires clearly stating the information is absent without inventing details. "
    "For contradiction_resolution questions, PASS requires noting both conflicting claims. "
    "For instruction_following / preference_following, evaluate adherence to the expected compliance rubric strictly.\n"
    'Output ONLY a single JSON object: {"grades": {"A": {"verdict": "PASS|PARTIAL|FAIL", "reason": "brief rubric rationale"}, ...}}.'
)


def _fmt_value(value: Any) -> str:
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    return str(value)


def _format_reference(ability: str, item: dict[str, Any]) -> str:
    """Extract reference expectations and disambiguating metadata across all 10 BEAM abilities."""
    parts: list[str] = []
    if ability == "abstention":
        parts.append(f"Ideal response: {item.get('ideal_response', '')}")
        if item.get("why_unanswerable"):
            parts.append(f"Why unanswerable: {item['why_unanswerable']}")
        return "\n".join(parts)
    if ability == "contradiction_resolution":
        parts.append(f"Ideal answer: {item.get('ideal_answer', '')}")
        for key, label in (("topic_questioned", "Topic"), ("tests_for", "Tests for")):
            if item.get(key):
                parts.append(f"{label}: {_fmt_value(item[key])}")
        return "\n".join(parts)
    if ability == "summarization":
        parts.append(f"Ideal summary: {item.get('ideal_summary', '')}")
        for key, label in (
            ("key_elements_tested", "Key elements"),
            ("synthesis_required", "Synthesis required"),
        ):
            if item.get(key):
                parts.append(f"{label}: {_fmt_value(item[key])}")
        return "\n".join(parts)
    if ability in ("instruction_following", "preference_following"):
        key = "instruction_being_tested" if ability == "instruction_following" else "preference_being_tested"
        for field, label in (
            (key, "Target rule"),
            ("expected_compliance", "Expected compliance"),
            ("compliance_indicators", "Compliance indicators"),
            ("non_compliance_signs", "Non-compliance signs"),
        ):
            if item.get(field):
                parts.append(f"{label}: {_fmt_value(item[field])}")
        return "\n".join(parts)

    parts.append(f"Reference answer: {item.get('answer', '')}")
    extras: dict[str, tuple[tuple[str, str], ...]] = {
        "temporal_reasoning": (
            ("calculation_required", "Calculation required"),
            ("time_points", "Time points"),
        ),
        "event_ordering": (("ordering_tested", "Ordering tested"),),
        "knowledge_update": (
            ("tests_retention_of", "Tests retention of"),
            ("potential_confusion", "Potential confusion"),
        ),
        "multi_session_reasoning": (("reasoning_steps", "Reasoning steps"),),
        "information_extraction": (("key_facts_tested", "Key facts tested"),),
    }
    for field, label in extras.get(ability, ()):
        if item.get(field):
            parts.append(f"{label}: {_fmt_value(item[field])}")
    return "\n".join(parts)


def format_turn_line(turn: dict[str, Any]) -> str:
    role = str(turn.get("role") or "unknown").capitalize()
    tid = turn.get("id")
    anchor = turn.get("time_anchor")
    prefix = f"[Time Anchor: {anchor}] " if anchor else ""
    turn_tag = f"[Turn {tid}] " if tid is not None else ""
    content = str(turn.get("content") or "")
    return f"{prefix}{turn_tag}{role}: {content}\n"


def load_conversation(parquet_path: Path, index: int) -> dict[str, Any]:
    """Load one BEAM conversation and normalize its sessions and 10-ability questions."""
    try:
        import pyarrow.parquet as pq
    except ModuleNotFoundError as exc:
        if exc.name != "pyarrow":
            raise
        raise ModuleNotFoundError(
            'Reading BEAM Parquet data requires PyArrow. Run python -m pip install -e ".[bench]"'
        ) from exc

    table = pq.read_table(parquet_path)
    if not 0 <= index < table.num_rows:
        raise IndexError(f"Conversation index {index} out of range (0..{table.num_rows - 1})")
    conv_id = str(table["conversation_id"][index].as_py())
    seed = table["conversation_seed"][index].as_py()
    batches = table["chat"][index].as_py()
    sessions: list[tuple[str, str]] = []
    for bi, batch in enumerate(batches):
        text = "".join(format_turn_line(turn) for turn in batch)
        sessions.append((f"beam_{conv_id}_batch_{bi + 1}", text))

    pq_raw = ast.literal_eval(table["probing_questions"][index].as_py())
    questions: list[dict[str, Any]] = []
    q_idx = 0
    for ability in sorted(pq_raw.keys()):
        for item in pq_raw[ability]:
            rubric = item.get("rubric") or []
            questions.append(
                {
                    "id": f"q-{q_idx:02d}",
                    "ability": ability,
                    "difficulty": item.get("difficulty", ""),
                    "question": str(item["question"]),
                    "reference": _format_reference(ability, item),
                    "rubric": rubric if isinstance(rubric, list) else [str(rubric)],
                }
            )
            q_idx += 1

    return {
        "conversation_id": conv_id,
        "index": index,
        "category": seed.get("category", ""),
        "title": seed.get("title", ""),
        "sessions": sessions,
        "total_chars": sum(len(t) for _, t in sessions),
        "total_turns": sum(len(b) for b in batches),
        "questions": questions,
    }


logger = logging.getLogger(__name__)
_INVALID_JSON_ESCAPE_RE = re.compile(r'\\(?:(["\\/bfnrt])|(u[0-9a-fA-F]{4})|(.))', re.DOTALL)


def _escape_invalid_backslashes(text: str) -> str:
    return _INVALID_JSON_ESCAPE_RE.sub(
        lambda m: m.group(0) if (m.group(1) or m.group(2)) else r"\\" + m.group(3),
        text,
    )


def _strip_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].removesuffix("```").strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start < 0:
            raise
        candidate = text[start:]
        try:
            obj, _ = json.JSONDecoder().raw_decode(candidate)
        except json.JSONDecodeError as exc:
            if not exc.msg.startswith(("Invalid \\escape", "Invalid \\u")):
                raise
            fixed = _escape_invalid_backslashes(candidate)
            obj, _ = json.JSONDecoder().raw_decode(fixed)
            logger.warning("Repaired invalid JSON escape in judge output (%s)", exc.msg)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object")
    return obj


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _check_or_write_manifest(path: Path, expected: dict[str, Any], *, resume: bool) -> None:
    if path.exists() and resume:
        existing = read(path)
        if existing != expected:
            raise ValueError(f"Resume manifest mismatch in {path}: expected {expected}, found {existing}")
        return
    write(path, expected)


def _strip_citations_for_judge(text: str) -> str:
    """Remove MCS inline [R1]-style handles so the Judge cannot identify the system."""
    return re.sub(r"\s*\[R\d+\]", "", text or "").strip()


def _usage_tokens(usage: Any) -> int:
    if not usage:
        return 0
    if usage.prompt_tokens is not None and usage.completion_tokens is not None:
        return int(usage.prompt_tokens) + int(usage.completion_tokens)
    return int(usage.total_tokens or 0)


def _select_questions(conv: dict[str, Any], max_questions: int | None) -> list[dict[str, Any]]:
    questions = conv["questions"]
    if max_questions is None:
        return questions
    return questions[: max(0, max_questions)]


class BeamCappedModel(CappedModel):
    """CappedModel variant with accurate kind labels, clean non-resume reset, and refunds."""

    def __init__(self, args, *, resume: bool = False):
        self.path = args.folder / "usage.json"
        if not resume and self.path.exists():
            self.path.unlink()
        super().__init__(args)
        if not hasattr(self, "lock"):
            self.lock = threading.Lock()

    def chat(self, messages, tools):
        system = messages[0]["content"]
        kind = {
            EXTRACT: "extract",
            RESOLVE: "resolve",
            SPEAKER_BIND: "bind",
            REPAIR: "repair",
            CHECK: "compact",
            BEAM_JUDGE_SYSTEM: "grade",
        }.get(system, "query")
        for attempt in range(5):
            with self.lock:
                if self.blocked or self.counts["charged"] + self.reserve > self.cap:
                    self.blocked = True
                    raise BudgetError("Global budget exhausted or endpoint unavailable")
                self.counts["charged"] += self.reserve
                self.counts["attempts"] += 1
                write(self.path, self.counts)
            try:
                result = CappedModel.__bases__[0].chat(self, messages, tools)
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                retryable = status in (429, 500, 502, 503, 504) or type(exc).__name__ in (
                    "APIConnectionError",
                    "APITimeoutError",
                )
                with self.lock:
                    if isinstance(exc, BudgetError) or status in (400, 401, 402, 403, 404, 429, 500, 502, 503, 504) or retryable:
                        self.counts["charged"] = max(0, self.counts["charged"] - self.reserve)
                    if status in (401, 402, 403, 404):
                        self.blocked = True
                    self.counts[type(exc).__name__] += 1
                    write(self.path, self.counts)
                if attempt == 4 or not retryable:
                    raise
                time.sleep(3 * 2**attempt)
                continue
            usage = result.trace.token_usage if result.trace else None
            with self.lock:
                self.counts[kind + "_calls"] += 1
                if usage and usage.prompt_tokens is not None and usage.completion_tokens is not None:
                    self.counts["charged"] += usage.prompt_tokens + usage.completion_tokens - self.reserve
                    self.counts[kind + "_input"] += usage.prompt_tokens
                    self.counts[kind + "_output"] += usage.completion_tokens
                    self.counts[kind + "_reasoning"] += usage.reasoning_tokens or 0
                write(self.path, self.counts)
            return result


def _make_model(
    folder: Path,
    model_name: str,
    base_url: str,
    cap: int,
    window: int = 50000,
    *,
    resume: bool = False,
    temperature: float | None = None,
    thinking: str = "disabled",
) -> BeamCappedModel:
    return BeamCappedModel(
        SimpleNamespace(
            model=model_name,
            base_url=base_url,
            folder=folder,
            cap=cap,
            window=window,
            temperature=temperature,
            thinking=thinking,
        ),
        resume=resume,
    )


def _healthcheck_meter() -> CachedMeter:
    meter = CachedMeter(Embedding(timeout=60))
    if meter.encode(["health"]).shape != (1, 1024):
        raise ValueError("Expected local BGE-M3 embedding service returning 1024-d vectors")
    return meter


def _graph_stats(graph: Graph) -> dict[str, Any]:
    au = audit(graph)
    ents = graph.store.rows("SELECT COUNT(*) FROM nodes WHERE kind='entity'")[0][0]
    facts = graph.store.rows("SELECT COUNT(*) FROM nodes WHERE kind='fact'")[0][0]
    evts = graph.store.rows("SELECT COUNT(*) FROM events")[0][0]
    docs = graph.store.rows("SELECT COUNT(*) FROM documents")[0][0]
    cuts = graph.store.rows("SELECT COUNT(*) FROM cuts")[0][0]
    np_rows = [
        list(r)
        for r in graph.store.rows("SELECT src, page, COUNT(*) FROM neighborhood_pages GROUP BY src, page")
    ]
    top = graph.store.rows(
        "SELECT src, COUNT(*) c FROM adjacency WHERE src LIKE 'E%' GROUP BY src ORDER BY c DESC LIMIT 3"
    )
    hubs = [
        {
            "name": graph.store.node(src)["name"],
            "degree": deg,
            "bytes": len(graph.associate(src).encode()),
        }
        for src, deg in top
    ]
    return {
        "entities": ents,
        "facts": facts,
        "events": evts,
        "chunks": docs,
        "cuts": cuts,
        "neighborhood_pages": np_rows,
        "top_hubs": hubs,
        "invalid_edges": au["invalid_edges"],
        "unreachable_or_unproved": au["unreachable_or_unproved"],
        "pending_vector_jobs": graph.store.rows("SELECT COUNT(*) FROM vector_jobs")[0][0],
    }


def run_build(conv: dict[str, Any], folder: Path, args) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    db_path = folder / "graph.db"
    ckpt = folder / "checkpoint"
    speakers = DEFAULT_SPEAKERS if getattr(args, "bind_speakers", True) else None
    _check_or_write_manifest(
        folder / "manifest.json",
        {
            "conversation_id": conv["conversation_id"],
            "model": args.model,
            "base_url": args.base_url,
            "window": args.window,
            "chunk_chars": args.chunk_chars,
            "auto_split": args.auto_split,
            "bind_speakers": bool(speakers),
            "code": code_fingerprint(),
        },
        resume=args.resume,
    )
    model = _make_model(
        folder,
        args.model,
        args.base_url,
        args.build_cap,
        args.window,
        resume=args.resume,
        temperature=getattr(args, "temperature", None),
    )
    meter = _healthcheck_meter()
    graph = Graph(
        str(db_path),
        llm=model,
        embedding=meter,
        budget=RequestBudget(window=args.window, strict=False, output=4096),
        auto_split=args.auto_split,
    )
    t0 = time.monotonic()
    last_log = [0]

    def on_progress(state: dict[str, Any]):
        stored = state.get("stored", 0)
        if stored and (stored - last_log[0] >= 20 or state.get("remaining") == 0):
            last_log[0] = stored
            print(
                f"  [build conv-{conv['conversation_id']}] stored={stored} rem={state.get('remaining')} "
                f"rej={state.get('rejected')} tok={model.counts['charged']}",
                flush=True,
            )

    try:
        ingest_state = graph.ingest_documents(
            conv["sessions"],
            checkpoint=ckpt,
            chunk_chars=args.chunk_chars,
            workers=args.build_workers,
            resolve_workers=getattr(args, "resolve_workers", 1),
            progress=on_progress,
            speakers=speakers,
            classify=bind_speakers,
            adapter=BeamDialogueAdapter(),
        )
        # Optional bounded pass after bulk commit to clean remaining hot centers.
        maint_info: dict[str, Any] = {}
        if args.auto_split:
            press = graph.pressure()
            centers = {r["src"] for r in press[:4]}
            if centers:
                try:
                    maint_info = graph.maintain(max_centers=4, centers=centers, apply=True, rounds=6)
                except (BudgetError, TooLarge) as exc:
                    maint_info = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
                    print(f"  [build conv-{conv['conversation_id']}] post_maintain stopped: {maint_info['error']}", flush=True)
        if meter:
            for _ in range(20):
                if not graph.store.rows("SELECT 1 FROM vector_jobs LIMIT 1"):
                    break
                graph.index.refresh(1000, batch_size=128)
        stats = _graph_stats(graph)
        if stats["pending_vector_jobs"]:
            print(
                f"  [build conv-{conv['conversation_id']}] warning: {stats['pending_vector_jobs']} vector jobs still pending",
                flush=True,
            )
        report = {
            "conversation_id": conv["conversation_id"],
            "category": conv["category"],
            "title": conv["title"],
            "total_chars": conv["total_chars"],
            "total_turns": conv["total_turns"],
            "chunk_chars": args.chunk_chars,
            "auto_split": args.auto_split,
            "seconds": round(time.monotonic() - t0, 2),
            "usage": dict(model.counts),
            "ingest_state": ingest_state,
            "post_maintain": maint_info,
            "graph_stats": stats,
            "vector_errors": meter.errors,
            "code": code_fingerprint(),
        }
        write(folder / "report.json", report)
        print(
            f"[build done] conv-{conv['conversation_id']}: {stats['entities']}E/{stats['facts']}F/{stats['events']}T "
            f"cuts={stats['cuts']} tok={model.counts['charged']} ({report['seconds']}s)",
            flush=True,
        )
        return report
    finally:
        graph.shutdown()


def _conv_fingerprint(conv: dict[str, Any]) -> str:
    payload = {
        "conversation_id": conv.get("conversation_id"),
        "sessions": conv.get("sessions", []),
        "questions": [
            {
                "id": q.get("id"),
                "ability": q.get("ability"),
                "question": q.get("question"),
                "reference": q.get("reference"),
                "rubric": q.get("rubric"),
            }
            for q in conv.get("questions", [])
        ],
    }
    return _sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _question_fingerprint(q: dict[str, Any]) -> str:
    payload = {
        "ability": q.get("ability"),
        "question": q.get("question"),
        "reference": q.get("reference"),
        "rubric": q.get("rubric"),
    }
    return _sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def run_mcs_qa(conv: dict[str, Any], db_path: Path, folder: Path, args) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    build_rep = db_path.parent / "report.json"
    build_fp = _sha256_text(build_rep.read_text(encoding="utf-8")) if build_rep.exists() else ""
    temperature = getattr(args, "temperature", None)
    answer_model = getattr(args, "answer_model", None) or args.model
    answer_thinking = bool(getattr(args, "answer_thinking", False))
    _check_or_write_manifest(
        folder / "manifest.json",
        {
            "conversation_id": conv["conversation_id"],
            "model": args.model,
            "base_url": args.base_url,
            "window": args.window,
            "max_turns": args.max_turns,
            "temperature": temperature,
            "answer_model": answer_model,
            "answer_thinking": answer_thinking,
            "tools": list(DEFAULT_NATIVE_READ_TOOLS),
            "build_report_sha": build_fp,
            "data_sha": _conv_fingerprint(conv),
            "code": code_fingerprint(),
        },
        resume=args.resume,
    )
    model = _make_model(
        folder,
        args.model,
        args.base_url,
        args.qa_cap,
        args.window,
        resume=args.resume,
        temperature=temperature,
    )
    meter = _healthcheck_meter()
    budget = RequestBudget(window=args.window, strict=False, output=4096)
    questions = _select_questions(conv, args.max_questions)
    read_tools = ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS))
    answerer_fn = None
    ans_model = None
    if answer_model != args.model or answer_thinking:
        ans_window = max(args.window, 60000 if answer_thinking else args.window)
        ans_output = 16384 if answer_thinking else 4096
        ans_budget = RequestBudget(window=ans_window, strict=False, output=ans_output)
        ans_temp = None if answer_thinking and temperature is None else temperature
        ans_model = _make_model(
            folder / "answerer_usage",
            answer_model,
            args.base_url,
            getattr(args, "answer_cap", 2_000_000),
            ans_window,
            resume=args.resume,
            temperature=ans_temp,
            thinking="enabled" if answer_thinking else "disabled",
        )

        def answerer_fn(payload):
            _, msgs, _ = fit_final_payload(payload, ans_budget)
            with request_scope(ans_budget):
                res = bounded_chat(ans_model, msgs, [], ans_budget)
            return AnswerResult(text=(res.content or "").strip(), trace=res.trace)

        answerer_fn.manages_budget = True

    def solve(q: dict[str, Any]) -> dict[str, Any]:
        out_file = folder / f"{q['id']}.json"
        if args.resume and out_file.exists():
            cached = read(out_file)
            if cached.get("termination") not in _BAD_TERMINATIONS:
                return cached
        g = Graph(str(db_path), readonly=True, embedding=meter, budget=budget, citation_memory=False)
        traces = []
        t0 = time.monotonic()
        try:
            agent = MemoryAgent(
                g,
                model,
                tools=read_tools,
                request_budget=budget,
                max_turns=args.max_turns,
                answerer=answerer_fn,
                on_trace=traces.append,
            )
            reply = agent.chat(q["question"])
        finally:
            g.shutdown()
        tr = traces[0] if traces else None
        tok = sum(_usage_tokens(c.token_usage) for c in (tr.llm_calls if tr else []))
        reason_tok = sum(
            int(getattr(c.token_usage, "reasoning_tokens", 0) or 0)
            for c in (tr.llm_calls if tr else [])
        )
        tools = [t.tool_name for t in (tr.tool_calls if tr else [])]
        rec = {
            "id": q["id"],
            "ability": q["ability"],
            "question": q["question"],
            "reply": reply,
            "tokens": tok,
            "reasoning_tokens": reason_tok,
            "seconds": round(time.monotonic() - t0, 2),
            "termination": tr.termination if tr else "error",
            "tools": tools,
            "used_refs": tr.used_refs if tr else [],
            "source_flow": tr.source_flow if tr else [],
        }
        write(out_file, rec)
        return rec

    t_start = time.monotonic()
    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.qa_workers) as pool:
        futs = {pool.submit(solve, q): q["id"] for q in questions}
        for done_n, fut in enumerate(as_completed(futs), 1):
            rows.append(fut.result())
            if done_n % 5 == 0 or done_n == len(questions):
                print(f"  [mcs conv-{conv['conversation_id']}] {done_n}/{len(questions)} tok={model.counts['charged']}", flush=True)
    rows.sort(key=lambda r: r["id"])
    tool_counts = Counter(t for r in rows for t in r["tools"])
    report = {
        "system": "mcs",
        "conversation_id": conv["conversation_id"],
        "model": args.model,
        "code": code_fingerprint(),
        "n": len(rows),
        "avg_tokens": round(sum(r["tokens"] for r in rows) / max(1, len(rows)), 1),
        "avg_seconds": round(sum(r["seconds"] for r in rows) / max(1, len(rows)), 2),
        "wall_seconds": round(time.monotonic() - t_start, 2),
        "usage": dict(model.counts),
        **({"answerer_usage": dict(ans_model.counts)} if ans_model is not None else {}),
        "tool_counts": dict(tool_counts),
        "terminations": dict(Counter(r["termination"] for r in rows)),
        "vector_errors": meter.errors,
    }
    write(folder / "report.json", report)
    return report


def run_rag_qa(conv: dict[str, Any], folder: Path, args) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    temperature = getattr(args, "temperature", None)
    _check_or_write_manifest(
        folder / "manifest.json",
        {
            "conversation_id": conv["conversation_id"],
            "model": args.model,
            "base_url": args.base_url,
            "window": args.window,
            "chunk_chars": args.chunk_chars,
            "rag_top_k": args.rag_top_k,
            "temperature": temperature,
            "prompt_sha": _sha256_text(RAG_SYSTEM),
            "data_sha": _conv_fingerprint(conv),
            "code": code_fingerprint(),
        },
        resume=args.resume,
    )
    model = _make_model(
        folder,
        args.model,
        args.base_url,
        args.qa_cap,
        args.window,
        resume=args.resume,
        temperature=temperature,
    )
    meter = _healthcheck_meter()
    questions = _select_questions(conv, args.max_questions)
    if not questions:
        report = {"system": f"rag_top{args.rag_top_k}", "conversation_id": conv["conversation_id"], "n": 0}
        write(folder / "report.json", report)
        return report

    chunks: list[tuple[str, str]] = []
    for sname, text in conv["sessions"]:
        for ci, part in enumerate(ranges(text, args.chunk_chars)):
            chunks.append((f"{sname}#{ci}", part))
    if not chunks:
        raise ValueError("Conversation produced zero chunks")
    chunk_texts = [p for _, p in chunks]
    vecs = []
    for start in range(0, len(chunk_texts), 32):
        vecs.append(meter.encode(chunk_texts[start : start + 32]))
    mat = np.vstack(vecs).astype(np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    mat = mat / np.maximum(norms, 1e-12)

    q_texts = [q["question"] for q in questions]
    q_vecs = meter.encode(q_texts).astype(np.float32)
    q_vecs = q_vecs / np.maximum(np.linalg.norm(q_vecs, axis=1, keepdims=True), 1e-12)
    sims = q_vecs @ mat.T

    def solve(idx: int, q: dict[str, Any]) -> dict[str, Any]:
        out_file = folder / f"{q['id']}.json"
        if args.resume and out_file.exists():
            cached = read(out_file)
            if not cached.get("error"):
                return cached
        order = np.argsort(-sims[idx])[: args.rag_top_k]
        # Restore chronological order inside the prompt for coherence.
        chosen = sorted(int(i) for i in order)
        context = "\n\n".join(f"[{chunks[i][0]}]\n{chunks[i][1]}" for i in chosen)
        messages = [
            {"role": "system", "content": RAG_SYSTEM},
            {"role": "user", "content": f"Retrieved conversation excerpts:\n\n{context}\n\nQuestion: {q['question']}"},
        ]
        t0 = time.monotonic()
        ans = model.chat(messages, [])
        usage = ans.trace.token_usage if ans.trace else None
        tok = _usage_tokens(usage)
        rec = {
            "id": q["id"],
            "ability": q["ability"],
            "question": q["question"],
            "reply": ans.content or "",
            "tokens": tok,
            "seconds": round(time.monotonic() - t0, 2),
            "retrieved_chunks": [chunks[i][0] for i in chosen],
        }
        write(out_file, rec)
        return rec

    t_start = time.monotonic()
    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.qa_workers) as pool:
        futs = {pool.submit(solve, i, q): q["id"] for i, q in enumerate(questions)}
        for done_n, fut in enumerate(as_completed(futs), 1):
            rows.append(fut.result())
            if done_n % 5 == 0 or done_n == len(questions):
                print(f"  [rag conv-{conv['conversation_id']}] {done_n}/{len(questions)} tok={model.counts['charged']}", flush=True)
    rows.sort(key=lambda r: r["id"])
    report = {
        "system": f"rag_top{args.rag_top_k}",
        "conversation_id": conv["conversation_id"],
        "n": len(rows),
        "chunk_count": len(chunks),
        "top_k": args.rag_top_k,
        "avg_tokens": round(sum(r["tokens"] for r in rows) / max(1, len(rows)), 1),
        "avg_seconds": round(sum(r["seconds"] for r in rows) / max(1, len(rows)), 2),
        "wall_seconds": round(time.monotonic() - t_start, 2),
        "usage": dict(model.counts),
    }
    write(folder / "report.json", report)
    return report


def run_fc_qa(conv: dict[str, Any], folder: Path, args) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    full_text = "\n\n".join(f"=== {sname} ===\n{text}" for sname, text in conv["sessions"])
    approx_tok = len(full_text.encode("utf-8")) // 4
    questions = _select_questions(conv, args.max_questions)
    if not questions:
        report = {"system": "fc", "conversation_id": conv["conversation_id"], "n": 0, "skipped": True, "reason": "no questions"}
        write(folder / "report.json", report)
        return report
    temperature = getattr(args, "temperature", None)
    _check_or_write_manifest(
        folder / "manifest.json",
        {
            "conversation_id": conv["conversation_id"],
            "model": args.model,
            "base_url": args.base_url,
            "window": args.window,
            "temperature": temperature,
            "prompt_sha": _sha256_text(FC_SYSTEM),
            "data_sha": _conv_fingerprint(conv),
            "code": code_fingerprint(),
        },
        resume=args.resume,
    )
    model = _make_model(
        folder,
        args.model,
        args.base_url,
        args.fc_cap,
        window=max(args.window, approx_tok + 16384),
        resume=args.resume,
        temperature=temperature,
    )

    # Probe one question first so an oversized window aborts cleanly without retrying all 20.
    def ask_one(q: dict[str, Any]) -> dict[str, Any]:
        out_file = folder / f"{q['id']}.json"
        if args.resume and out_file.exists():
            cached = read(out_file)
            if not cached.get("error"):
                return cached
        messages = [
            {"role": "system", "content": FC_SYSTEM},
            {"role": "user", "content": f"Full conversation history:\n\n{full_text}\n\nQuestion: {q['question']}"},
        ]
        t0 = time.monotonic()
        ans = model.chat(messages, [])
        usage = ans.trace.token_usage if ans.trace else None
        tok = _usage_tokens(usage)
        rec = {
            "id": q["id"],
            "ability": q["ability"],
            "question": q["question"],
            "reply": ans.content or "",
            "tokens": tok,
            "seconds": round(time.monotonic() - t0, 2),
        }
        write(out_file, rec)
        return rec

    t_start = time.monotonic()
    rows: list[dict[str, Any]] = []
    try:
        rows.append(ask_one(questions[0]))
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        msg = str(exc).lower()
        is_window_or_cap = isinstance(exc, BudgetError) or status == 400 or any(
            k in msg for k in ("context", "length", "too large", "maximum")
        )
        if not is_window_or_cap:
            raise
        report = {
            "system": "fc",
            "conversation_id": conv["conversation_id"],
            "skipped": True,
            "reason": f"{type(exc).__name__}: {str(exc)[:200]}",
            "approx_tokens": approx_tok,
        }
        write(folder / "report.json", report)
        print(f"  [fc conv-{conv['conversation_id']}] skipped: {report['reason']}", flush=True)
        return report

    errors: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=min(args.qa_workers, 4)) as pool:
        futs = {pool.submit(ask_one, q): q for q in questions[1:]}
        for done_n, fut in enumerate(as_completed(futs), 2):
            q = futs[fut]
            try:
                rows.append(fut.result())
            except Exception as exc:
                errors.append({"id": q["id"], "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            if done_n % 5 == 0 or done_n == len(questions):
                print(f"  [fc conv-{conv['conversation_id']}] {done_n}/{len(questions)} tok={model.counts['charged']}", flush=True)
    rows.sort(key=lambda r: r["id"])
    partial_skip = len(errors) > 0
    report = {
        "system": "fc",
        "conversation_id": conv["conversation_id"],
        "model": args.model,
        "code": code_fingerprint(),
        "n": len(rows),
        "skipped": partial_skip,
        "errors": errors,
        "approx_tokens": approx_tok,
        "avg_tokens": round(sum(r["tokens"] for r in rows) / max(1, len(rows)), 1),
        "avg_seconds": round(sum(r["seconds"] for r in rows) / max(1, len(rows)), 2),
        "wall_seconds": round(time.monotonic() - t_start, 2),
        "usage": dict(model.counts),
    }
    write(folder / "report.json", report)
    return report


def run_judge(conv: dict[str, Any], runs: dict[str, Path], folder: Path, args) -> dict[str, Any]:
    import random

    folder.mkdir(parents=True, exist_ok=True)
    judge_code = code_fingerprint()
    judge_prompt_sha = _sha256_text(BEAM_JUDGE_SYSTEM)
    judge_temperature = getattr(args, "judge_temperature", 0.0)
    model = _make_model(
        folder,
        args.model,
        args.base_url,
        args.judge_cap,
        min(args.window, 24000),
        resume=args.resume,
        temperature=judge_temperature,
    )
    questions = _select_questions(conv, args.max_questions)
    labels = sorted(runs.keys())
    rng = random.Random(args.seed)
    letters = "ABCDEFGHIJ"

    # Build deterministic shuffled blind order per question.
    orders: dict[str, dict[str, str]] = {}
    for q in questions:
        shuffled = list(labels)
        rng.shuffle(shuffled)
        orders[q["id"]] = {letters[i]: lab for i, lab in enumerate(shuffled)}

    def grade_one(q: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        out_file = folder / f"{q['id']}.json"
        mapping = orders[q["id"]]
        cands = {}
        answer_hashes: dict[str, str] = {}
        for letter, lab in mapping.items():
            rec = read(runs[lab] / f"{q['id']}.json")
            if rec.get("termination") in _BAD_TERMINATIONS:
                raise ValueError(
                    f"Refusing to judge {lab}/{q['id']} with termination={rec.get('termination')!r}"
                )
            raw_reply = _strip_citations_for_judge(rec["reply"])
            if len(raw_reply) > 24000:
                raw_reply = raw_reply[:24000] + "\n[TRUNCATED]"
            cands[letter] = raw_reply
            answer_hashes[lab] = _sha256_text(raw_reply)
        if args.resume and out_file.exists():
            cached = read(out_file)
            q_sha = _question_fingerprint(q)
            if (
                set(cached.get("verdicts", {}).keys()) == set(labels)
                and cached.get("judge_model") == args.model
                and cached.get("judge_base_url") == args.base_url
                and cached.get("judge_prompt_sha") == judge_prompt_sha
                and cached.get("code") == judge_code
                and cached.get("seed") == args.seed
                and cached.get("judge_temperature") == judge_temperature
                and cached.get("question_sha") == q_sha
                and cached.get("order") == mapping
                and cached.get("answer_hashes") == answer_hashes
            ):
                return q["id"], cached
        payload = {
            "ability": q["ability"],
            "question": q["question"],
            "reference": q["reference"],
            "rubric": q["rubric"],
            "candidates": cands,
        }
        messages = [
            {"role": "system", "content": BEAM_JUDGE_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        last_err = None
        retry_messages = messages
        for _ in range(5):
            try:
                ans = model.chat(retry_messages, [])
                parsed = _strip_json(ans.content or "")
                grades = parsed["grades"]
                verdicts = {}
                for letter, lab in mapping.items():
                    if letter not in grades:
                        raise KeyError(f"missing grade key {letter!r}; expected {sorted(mapping)}")
                    g = grades[letter]
                    if isinstance(g, str):
                        v = g.upper().strip()
                        reason = ""
                    else:
                        v = str(g["verdict"]).upper().strip()
                        reason = str(g.get("reason", ""))[:600]
                    if v not in ("PASS", "PARTIAL", "FAIL"):
                        raise ValueError(f"Invalid verdict: {v}")
                    score = 1.0 if v == "PASS" else (0.5 if v == "PARTIAL" else 0.0)
                    verdicts[lab] = {
                        "verdict": v,
                        "score": score,
                        "reason": reason,
                    }
                item = {
                    "ability": q["ability"],
                    "question": q["question"],
                    "question_sha": _question_fingerprint(q),
                    "order": mapping,
                    "judge_model": args.model,
                    "judge_base_url": args.base_url,
                    "judge_prompt_sha": judge_prompt_sha,
                    "code": judge_code,
                    "seed": args.seed,
                    "judge_temperature": judge_temperature,
                    "answer_hashes": answer_hashes,
                    "verdicts": verdicts,
                }
                write(out_file, item)
                return q["id"], item
            except Exception as exc:
                last_err = exc
                retry_messages = [
                    messages[0],
                    {
                        "role": "user",
                        "content": (
                            f"{messages[1]['content']}\n\n"
                            f"Previous output was invalid ({type(exc).__name__}: {str(exc)[:160]}). "
                            f"Output valid JSON with EVERY key in {sorted(mapping)}."
                        ),
                    },
                ]
        raise RuntimeError(f"Judge failed for {q['id']}: {last_err}")

    per_q: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=args.qa_workers) as pool:
        futs = {pool.submit(grade_one, q): q["id"] for q in questions}
        for fut in as_completed(futs):
            qid, res = fut.result()
            per_q[qid] = res

    summary: dict[str, Any] = {}
    for lab in labels:
        counts = Counter()
        by_ab: dict[str, dict[str, Any]] = {}
        tot_score = 0.0
        for q in questions:
            item = per_q[q["id"]]
            v = item["verdicts"][lab]
            counts[v["verdict"]] += 1
            tot_score += v["score"]
            ab = item["ability"]
            slot = by_ab.setdefault(ab, {"n": 0, "pass": 0, "partial": 0, "fail": 0, "score_sum": 0.0})
            slot["n"] += 1
            slot[v["verdict"].lower()] += 1
            slot["score_sum"] += v["score"]
        for slot in by_ab.values():
            slot["pass_rate"] = round(slot["pass"] / slot["n"], 4)
            slot["rubric_score"] = round(slot["score_sum"] / slot["n"], 4)
        n = len(questions)
        summary[lab] = {
            "n": n,
            "pass_rate": round(counts["PASS"] / max(1, n), 4),
            "rubric_score": round(tot_score / max(1, n), 4),
            "counts": dict(counts),
            "by_ability": by_ab,
        }

    report = {
        "conversation_id": conv["conversation_id"],
        "model": args.model,
        "code": code_fingerprint(),
        "summary": summary,
        "per_question": dict(sorted(per_q.items())),
        "usage": dict(model.counts),
    }
    write(folder / "report.json", report)
    print(f"[judge done] conv-{conv['conversation_id']}:", {k: (v["pass_rate"], v["rubric_score"], v["counts"]) for k, v in summary.items()}, flush=True)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--tier", choices=tuple(TIER_FILES.keys()), default="100K")
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--chunk-chars", type=int, default=2400)
    p.add_argument("--rag-top-k", type=int, default=10)
    p.add_argument("--max-turns", type=int, default=12)
    p.add_argument("--max-questions", type=int, default=None)
    p.add_argument("--build-workers", type=int, default=6)
    p.add_argument("--resolve-workers", type=int, default=1)
    p.add_argument("--qa-workers", type=int, default=6)
    p.add_argument("--auto-split", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--bind-speakers", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--include-fc", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--temperature", type=float, default=None)
    p.add_argument("--judge-temperature", type=float, default=0.0)
    p.add_argument("--answer-model", default=None)
    p.add_argument("--answer-thinking", action="store_true")
    p.add_argument("--answer-cap", type=int, default=2_000_000)
    p.add_argument("--build-cap", type=int, default=5_000_000)
    p.add_argument("--qa-cap", type=int, default=3_500_000)
    p.add_argument("--fc-cap", type=int, default=6_000_000)
    p.add_argument("--judge-cap", type=int, default=1_200_000)
    args = p.parse_args()

    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")

    parquet_path = args.data_dir / TIER_FILES[args.tier]
    conv = load_conversation(parquet_path, args.index)
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        print(
            f"=== BEAM {args.tier} idx={args.index} id={conv['conversation_id']} "
            f"({conv['category']}: {conv['title']}) | {conv['total_turns']} turns, "
            f"{conv['total_chars']} chars, {len(conv['questions'])} Qs ===",
            flush=True,
        )
        build_dir = args.folder / "mcs_build"
        build_expected = {
            "conversation_id": conv["conversation_id"],
            "model": args.model,
            "base_url": args.base_url,
            "window": args.window,
            "chunk_chars": args.chunk_chars,
            "auto_split": args.auto_split,
            "bind_speakers": args.bind_speakers,
            "code": code_fingerprint(),
        }
        build_manifest = build_dir / "manifest.json"
        reuse_build = (
            args.resume
            and (build_dir / "report.json").exists()
            and build_manifest.exists()
            and read(build_manifest) == build_expected
        )
        if args.resume and (build_dir / "report.json").exists() and not reuse_build:
            raise ValueError(
                f"Existing build in {build_dir} does not match current config/model/code; use a new folder."
            )
        if not reuse_build:
            run_build(conv, build_dir, args)
        mcs_dir = args.folder / "mcs_qa"
        run_mcs_qa(conv, build_dir / "graph.db", mcs_dir, args)
        rag_dir = args.folder / "rag_qa"
        run_rag_qa(conv, rag_dir, args)
        runs = {"mcs": mcs_dir, "rag": rag_dir}
        if args.include_fc:
            fc_dir = args.folder / "fc_qa"
            fc_rep = run_fc_qa(conv, fc_dir, args)
            if not fc_rep.get("skipped"):
                runs["fc"] = fc_dir
        run_judge(conv, runs, args.folder / "judge", args)


if __name__ == "__main__":
    main()
