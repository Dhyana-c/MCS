"""Evaluate an already-built native Graph DB on the official LoCoMo QA subset."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean
from types import SimpleNamespace

from bench.locomo.adapter import LoCoMoDialogueAdapter
from bench.locomo.answer_format import FORMAT_ONLY_PROMPT, LoCoMoAnswerFormatter
from bench.locomo.native_eval import (
    DEFAULT_DATA,
    official_score,
    ranges_for_turns,
    read_turn_ids,
    select_questions,
    sessions,
    split_evidence_ids,
    summarize,
)
from bench.multihop_rag.full_eval import CachedMeter, CappedModel
from bench.multihop_rag.official_probe import code_fingerprint, run_lock
from bench.stress.admission import backup
from mcs import Embedding, RequestBudget
from mcs.core.checkpoint import read, write
from mcs.core.request_budget import request_scope
from mcs_agent import create_agent
from mcs_agent.answerer import AnswerResult
from mcs_agent.focus import fit_final_payload
from mcs_agent.llms import bounded_chat

_BAD_TERMINATIONS = frozenset({"error", "budget", "truncated", "shutting_down"})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--source-db", type=Path, required=True)
    p.add_argument("--data", type=Path, default=DEFAULT_DATA)
    p.add_argument("--sample", default="conv-26")
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--chunk", type=int, default=1400)
    p.add_argument("--speaker-identity", action="store_true")
    p.add_argument(
        "--turn-lines",
        action="store_true",
        help="Match turn_agent_ingest source offsets (timestamped Speaker lines without roster header).",
    )
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--thinking", choices=("disabled", "enabled"), default="disabled")
    p.add_argument("--temperature", type=float, default=None)
    p.add_argument("--answer-model", default=None)
    p.add_argument("--answer-format", choices=("default", "postprocess"), default="default")
    p.add_argument("--answer-thinking", choices=("disabled", "enabled"), default="disabled")
    p.add_argument("--answer-cap", type=int, default=1_500_000)
    p.add_argument("--ensure-derived", action="store_true")
    p.add_argument("--summarize-hubs", action="store_true")
    p.add_argument("--checkpoints", action="store_true")
    p.add_argument("--metacognition", action="store_true")
    p.add_argument(
        "--metacognition-mode",
        choices=("off", "state", "hint", "policy"),
        default=None,
    )
    subset = p.add_mutually_exclusive_group()
    subset.add_argument("--only-adversarial", action="store_true", help="Select category 5 only")
    subset.add_argument(
        "--exclude-adversarial",
        action="store_true",
        help="Exclude category-5 adversarial items (official 1,540-question LoCoMo subset).",
    )
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--cap", type=int, default=3_000_000)
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        evaluate(args)


def evaluate(args):
    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")
    raw = args.data.read_bytes()
    record = next(r for r in json.loads(raw) if r["sample_id"] == args.sample)
    if args.turn_lines:
        conv = record["conversation"]
        identities = {conv["speaker_a"]: "P1", conv["speaker_b"]: "P2"}
        docs = []
        for doc_name, _, session_turns in sessions(record, speaker_identity=False):
            ts = conv[doc_name + "_date_time"]
            lines = []
            for t in session_turns:
                line = f"[{ts}] Speaker {identities[t.speaker]} ({t.speaker}): {t.text}"
                if t.caption:
                    line += f" [shared image: {t.caption}]"
                lines.append(line + "\n")
            docs.append((doc_name, "".join(lines), session_turns))
    else:
        docs = list(
            sessions(record, speaker_identity=args.speaker_identity, chunk_chars=args.chunk)
        )
    selected = select_questions(
        record, args.count, args.seed, exclude_adversarial=args.exclude_adversarial,
        only_adversarial=args.only_adversarial,
    )
    config = dict(
        source_db=str(args.source_db.resolve()),
        data_sha=hashlib.sha256(raw).hexdigest(),
        sample=args.sample,
        ids=[i for i, _ in selected],
        speaker_identity=args.speaker_identity,
        turn_lines=args.turn_lines,
        chunk=args.chunk,
        model=args.model,
        base_url=args.base_url,
        thinking=args.thinking,
        temperature=args.temperature,
        answer_model=args.answer_model or args.model,
        answer_thinking=args.answer_thinking,
        ensure_derived=args.ensure_derived,
        summarize_hubs=args.summarize_hubs,
        checkpoints=args.checkpoints,
        metacognition=args.metacognition,
        metacognition_mode=args.metacognition_mode,
        exclude_adversarial=args.exclude_adversarial,
        only_adversarial=args.only_adversarial,
        window=args.window,
        cap=args.cap,
        answer_format=args.answer_format,
        answer_prompt=FORMAT_ONLY_PROMPT if args.answer_format == "postprocess" else None,
        code=code_fingerprint(),
        runner=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    cp = args.folder / "config.json"
    if cp.exists():
        if not args.resume or read(cp) != config:
            raise ValueError("Resume needs identical configuration/code/data")
    else:
        write(cp, config)

    graph_path = args.folder / "graph.db"
    if not graph_path.exists():
        staging = args.folder / "graph.partial.db"
        backup(args.source_db, staging)
        staging.replace(graph_path)

    model = CappedModel(args)
    meter = CachedMeter(Embedding(timeout=60))
    if meter.encode(["health"]).shape != (1, 1024):
        raise ValueError("Expected BGE-M3 embedding service")
    answer_model_name = args.answer_model or args.model
    answer_thinking = args.answer_thinking == "enabled"
    answerer_fn = None
    if answer_model_name != args.model or answer_thinking:
        ans_window = max(args.window, 60000 if answer_thinking else args.window)
        ans_output = 16384 if answer_thinking else 4096
        ans_budget = RequestBudget(window=ans_window, strict=False, output=ans_output)
        ans_temp = None if answer_thinking and args.temperature is None else args.temperature
        ans_model = CappedModel(
            SimpleNamespace(
                model=answer_model_name,
                base_url=args.base_url,
                folder=args.folder / "answerer_usage",
                cap=args.answer_cap,
                window=ans_window,
                thinking="enabled" if answer_thinking else "disabled",
                temperature=ans_temp,
            )
        )
        ans_model.path.parent.mkdir(parents=True, exist_ok=True)

        def answerer_fn(payload):
            _, msgs, _ = fit_final_payload(payload, ans_budget)
            with request_scope(ans_budget):
                res = bounded_chat(ans_model, msgs, [], ans_budget)
            return AnswerResult(text=(res.content or "").strip(), trace=res.trace)

        answerer_fn.manages_budget = True

    agent = create_agent(
        str(graph_path),
        citation_memory=False,
        llm=model,
        embedding=meter,
        budget=RequestBudget(window=args.window, strict=False, output=8192),
        allow_learn=False,
        answerer=answerer_fn,
        metacognition=args.metacognition,
        metacognition_mode=args.metacognition_mode,
    )
    fmt_model = model
    if args.answer_format == "postprocess" and args.thinking == "enabled":
        fmt_model = CappedModel(
            SimpleNamespace(
                model=args.model,
                base_url=args.base_url,
                folder=args.folder / "format_usage",
                cap=args.cap,
                window=args.window,
                thinking="disabled",
                temperature=args.temperature,
            )
        )
        fmt_model.path.parent.mkdir(parents=True, exist_ok=True)
    formatter = (
        LoCoMoAnswerFormatter(fmt_model, RequestBudget(window=args.window, strict=False, output=1024))
        if args.answer_format == "postprocess" else None
    )
    graph = agent.memory
    if args.ensure_derived:
        adapter = LoCoMoDialogueAdapter()
        if not graph.store.rows("SELECT 1 FROM chunk_frames LIMIT 1"):
            graph.build_frames(adapter=adapter)
        if not graph.store.rows("SELECT 1 FROM source_docs LIMIT 1"):
            graph.build_catalog(adapter=adapter)
    if args.summarize_hubs and not graph.store.rows("SELECT 1 FROM summaries WHERE scope='hub' LIMIT 1"):
        graph.summarize_hubs()
    if args.checkpoints and not graph.checkpoints():
        graph.build_checkpoints()
    progress_file = args.folder / "progress.json"

    def progress(state):
        write(progress_file, state)
        print(state, flush=True)

    try:
        turns = ranges_for_turns(docs)
        rows = {}
        for i, q in selected:
            f = args.folder / f"q-{i}.json"
            if f.exists():
                r = read(f)
                if r["question"] != q["question"]:
                    raise ValueError("Cached question mismatch")
                if r.get("termination") in _BAD_TERMINATIONS or not str(r.get("raw_reply") or "").strip():
                    continue
                rows[i] = r

        def query_one(i, q):
            local = copy.copy(agent)
            traces = []
            local.on_trace = traces.append
            start = time.monotonic()
            reply = local.chat(q["question"])
            if (
                model.blocked
                or not traces
                or not traces[-1].llm_calls
                or traces[-1].total_tokens is None
            ):
                raise RuntimeError("Missing complete model usage or budget exhausted")
            trace = traces[-1]
            if trace.termination in _BAD_TERMINATIONS or not str(reply or "").strip():
                raise RuntimeError(f"Bad query termination ({trace.termination}) or empty reply")
            actual, full = read_turn_ids(graph, trace, turns)
            formatted, fmt_tokens = formatter(q["question"], reply) if formatter else (reply, 0)
            row = dict(
                id=i,
                question=q["question"],
                category=q["category"],
                raw_reply=reply,
                reply=formatted,
                score=official_score(formatted, q),
                gold_turns=q.get("evidence", []),
                gold_turns_split=split_evidence_ids(q.get("evidence", [])),
                read_turns=actual,
                full_turns=full,
                format_tokens=fmt_tokens,
                tokens=trace.total_tokens + fmt_tokens,
                seconds=time.monotonic() - start,
                termination=trace.termination,
                observations=trace.observations,
                used_refs=trace.used_refs,
                tools=[t.tool_name for t in trace.tool_calls],
                event_counts=dict(Counter(e.kind for e in trace.context_events)),
            )
            write(args.folder / f"q-{i}.json", row)
            return i, row

        progress(dict(phase="query", completed=len(rows), total=len(selected)))
        with ThreadPoolExecutor(args.workers) as pool:
            futures = [pool.submit(query_one, i, q) for i, q in selected if i not in rows]
            for f in as_completed(futures):
                i, row = f.result()
                rows[i] = row
                progress(
                    dict(
                        phase="query",
                        completed=len(rows),
                        total=len(selected),
                        charged=model.counts["charged"],
                    )
                )
        summary = summarize(list(rows.values()))
        scored = [r for r in rows.values() if r["category"] != 5 and r["gold_turns_split"]]
        split_ev_rec = (
            mean(
                len(set(r["gold_turns_split"]) & set(r["read_turns"]))
                / len(set(r["gold_turns_split"]))
                for r in scored
            )
            if scored
            else None
        )
        split_all_ev = (
            mean(set(r["gold_turns_split"]) <= set(r["read_turns"]) for r in scored)
            if scored
            else None
        )
        report = dict(
            **summary,
            split_evidence_recall=split_ev_rec,
            split_all_evidence_read=split_all_ev,
            usage=dict(model.counts),
            graph_summary=graph.graph_summary(),
            vector_errors=meter.errors,
        )
        write(args.folder / "report.json", report)
        progress(dict(phase="complete", completed=len(rows), total=len(selected), report=report))
    finally:
        graph.shutdown()


if __name__ == "__main__":
    main()
