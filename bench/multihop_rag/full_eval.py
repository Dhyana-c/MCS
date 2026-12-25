"""Checkpointed full-corpus run. Document retrieval with optional answer grading."""

import argparse
import hashlib
import os
import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

from mcs import Embedding, RequestBudget
from mcs.core.checkpoint import read, write
from mcs.core.ingest import EXTRACT, RESOLVE
from mcs.core.request_budget import BudgetError
from mcs.core.supplement import REPAIR
from mcs_agent import create_agent
from mcs_agent.llms import OpenAIAgentLLM

from .data import MultiHopDataLoader
from .graph_eval import Meter, save
from .graph_metrics import answer_question, snapshot
from .metrics import aggregate_metrics
from .repair import JUDGE, grade, repair


class CachedMeter(Meter):
    """Bounded cache for vectors reused during commit-time candidate checks."""

    def __init__(self, encoder):
        super().__init__(encoder)
        self.lock = threading.Lock()
        self.cache = {}

    def encode(self, texts):
        import numpy as np

        with self.lock:
            hits = {t: self.cache[t] for t in texts if t in self.cache}
            missing = list(dict.fromkeys(t for t in texts if t not in hits))
            if missing:
                self.texts += len(missing)
        if missing:
            try:
                # The local ONNX service pads a whole batch to its longest sequence.
                # Keep long source chunks separate from short entity descriptions.
                groups = []
                for t in sorted(missing, key=lambda x: len(x.encode())):
                    if not groups or len(t.encode()) > max(180, 2 * len(groups[-1][0].encode())):
                        groups.append([])
                    groups[-1].append(t)
                with self.lock:
                    self.calls += len(groups)
                missing = [t for group in groups for t in group]
                values = np.concatenate([self.encoder.encode(group) for group in groups])
            except Exception:
                with self.lock:
                    self.errors += 1
                raise
            with self.lock:
                for t, v in zip(missing, values, strict=True):
                    hits[t] = self.cache[t] = v.copy()
                while len(self.cache) > 4096:
                    del self.cache[next(iter(self.cache))]
        return np.stack([hits[t] for t in texts])


class CappedModel(OpenAIAgentLLM):
    """Reserve a window before a call and settle with provider usage. Keep unknown charges."""

    def __init__(self, args):
        thinking = getattr(args, "thinking", "disabled")
        temperature = getattr(args, "temperature", None)
        super().__init__(
            args.model,
            os.environ["MCS_API_KEY"],
            args.base_url,
            thinking=thinking,
            temperature=temperature,
        )
        self.lock = threading.Lock()
        self.path = args.folder / "usage.json"
        self.counts = Counter(read(self.path)) if self.path.exists() else Counter()
        self.cap = args.cap
        self.reserve = getattr(args, "window", 50000)
        self.blocked = False

    def chat(self, messages, tools):
        system = messages[0]["content"]
        kind = {EXTRACT: "extract", RESOLVE: "resolve", REPAIR: "repair", JUDGE: "grade"}.get(
            system, "query"
        )
        for attempt in range(5):
            with self.lock:
                if self.blocked or self.counts["charged"] + self.reserve > self.cap:
                    self.blocked = True
                    raise BudgetError("Global budget exhausted or endpoint unavailable")
                self.counts["charged"] += self.reserve
                self.counts["attempts"] += 1
                write(self.path, self.counts)
            try:
                result = super().chat(messages, tools)
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                with self.lock:
                    if isinstance(exc, BudgetError) or status in (400, 401, 402, 403, 404, 429):
                        self.counts["charged"] -= self.reserve
                    if status in (401, 402, 403, 404):
                        self.blocked = True
                    self.counts[type(exc).__name__] += 1
                    write(self.path, self.counts)
                if attempt == 4 or not (
                    status in (429, 500, 502, 503, 504)
                    or type(exc).__name__ in ("APIConnectionError", "APITimeoutError")
                ):
                    raise
                time.sleep(3 * 2**attempt)
                continue
            usage = result.trace.token_usage if result.trace else None
            with self.lock:
                self.counts[kind + "_calls"] += 1
                if usage and usage.prompt_tokens and usage.completion_tokens is not None:
                    self.counts["charged"] += (
                        usage.prompt_tokens + usage.completion_tokens - self.reserve
                    )
                    self.counts[kind + "_input"] += usage.prompt_tokens
                    self.counts[kind + "_output"] += usage.completion_tokens
                    self.counts[kind + "_reasoning"] += usage.reasoning_tokens or 0
                write(self.path, self.counts)
            return result


def build(g, docs, args, report):
    folder = args.folder

    def progress(state):
        report.update(state)
        report["usage"] = (
            dict(g.writer.llm.counts)
            if isinstance(g.writer.llm, CappedModel)
            else read(folder / "usage.json")
        )
        if report["remaining"] % 10 == 0:
            report["stored_chunks"] = g.store.rows("SELECT count(*) FROM documents")[0][0]
            report["stored_articles"] = g.store.rows(
                "SELECT count(*) FROM (SELECT d.doc FROM documents d JOIN originals o ON d.doc=o.doc GROUP BY d.doc HAVING count(*)=json_array_length(o.lengths))"
            )[0][0]
        save(folder, report)

    documents = ((d.url, f"{d.title}\n{d.source} | {d.published_at}\n{d.body}") for d in docs)
    g.ingest_documents(
        documents,
        checkpoint=folder,
        chunk_chars=args.chunk,
        workers=args.workers,
        resolve_workers=getattr(args, "resolve_workers", 1),
        progress=progress,
    )
    for d in docs:
        body = "".join(
            r[0]
            for r in g.store.rows(
                "SELECT body FROM documents WHERE doc=? ORDER BY cast(chunk AS INTEGER)", d.url
            )
        )
        if body != f"{d.title}\n{d.source} | {d.published_at}\n{d.body}":
            raise ValueError("Article reconstruction failed")
    report["stored_chunks"] = g.store.rows("SELECT count(*) FROM documents")[0][0]
    report["stored_articles"] = len(docs)
    report["verified_articles"] = len(docs)
    report["quarantined"] = dict(
        Counter(
            item["section"]
            for path in (folder / "quarantine").glob("*.json")
            for item in read(path)["rejected"]
        )
    )
    if g.store.rows("SELECT 1 FROM vector_jobs LIMIT 1"):
        raise RuntimeError("Index not ready")
    report["status"] = "checking"
    save(folder, report)
    report["graph"] = snapshot(g)


def evaluate(agent, traces, questions, folder, report, model):
    width = report.get("query_workers", 1)

    def answer(q):
        path = folder / "answers" / (q.query_id + ".json")
        if not path.exists():
            result = answer_question(agent, q, traces if width == 1 else [], model)
            write(path, result)
        row = read(path)
        if not row.get("citation_formats"):
            for name in ("cited_recall", "cited_sentence_recall", "full_chunk_recall"):
                row[name] = None
        return row

    results = []
    with ThreadPoolExecutor(width) as pool:
        for result in pool.map(answer, questions):
            results.append(result)
            report.update(
                answered=len(results),
                usage=dict(model.counts)
                if isinstance(model, CappedModel)
                else read(folder / "usage.json"),
                terminations=dict(Counter(r["termination"] for r in results)),
            )
            report["metrics"] = {}
            for t in ["all", *sorted(set(r["type"] for r in results))]:
                group = [r for r in results if t == "all" or r["type"] == t]
                stats = report["metrics"][t] = dict(n=len(group))
                for key in (
                    "exact",
                    "citation_precision",
                    "cited_recall",
                    "cited_sentence_recall",
                    "gold_span_coverage",
                    "chunk_recall_at_5",
                    "seconds",
                ):
                    values = [r[key] for r in group if r.get(key) is not None]
                    stats[key] = mean(values) if values else None
                    stats[key + "_n"] = len(values)
            save(folder, report)
    if all("ranked" in r for r in results):
        report["evidence_retrieval"] = aggregate_metrics(results, [2, 4, 10])
        for name in ("ranked_docs", "ranked_used", "ranked_evidence"):
            if all(name in row for row in results):
                report[name] = aggregate_metrics(
                    [dict(row, ranked=row[name]) for row in results], [2, 4, 10]
                )
        if all("observations" in r for r in results):
            report["source_diagnostics"] = dict(
                disagreements=sum(r["citation_disagreement"] for r in results)
            )
            for kind in report["metrics"]:
                group = [r for r in results if r["gold"] and kind in ("all", r["type"])]
                if group:
                    report["source_diagnostics"][kind] = dict(
                        n=len(group),
                        **{
                            name: sum(set(r["gold"]).issubset(r[name]) for r in group)
                            for name in ("ranked_docs", "read_docs", "shown_docs", "ranked")
                        },
                        top10=sum(set(r["gold"]).issubset(r["ranked_used"][:10]) for r in group),
                        sentences=sum(r["cited_sentence_recall"] == 1 for r in group),
                    )
        if "ranked_used" in report:
            report["retrieval_summary"] = dict(
                ranking="ranked_used", **report["ranked_used"].get("overall", {"n": 0})
            )
        save(folder, report)


def retry_output(folder, questions, window, *, grade_answers=False):
    """Keep the first report immutable. Select retries by termination alone."""
    first = read(folder / "report.json")
    if first.get("status") != "complete" or first.get("answered") != len(questions):
        raise ValueError("Only completed evaluations can retry failures")
    out = folder / "retry"
    groups = ("answers", "grades") if grade_answers else ("answers",)
    for name in groups:
        (out / name).mkdir(parents=True, exist_ok=True)
    ids = []
    for q in questions:
        name = q.query_id + ".json"
        row = read(folder / "answers" / name)
        if row["termination"] not in ("implicit", "finalized", "finish"):
            ids.append(q.query_id)
    settings = dict(ids=ids, window=window)
    if (out / "config.json").exists() and read(out / "config.json") != settings:
        raise ValueError("Mismatched retry settings")
    write(out / "config.json", settings)
    for q in questions:
        if q.query_id not in ids:
            for group in groups:
                path = folder / group / (q.query_id + ".json")
                if path.exists():
                    write(out / group / path.name, read(path))
    return out, first, ids


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--model", default=os.getenv("MCS_MODEL"))
    p.add_argument("--base-url", default=os.getenv("MCS_BASE_URL"))
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--resolve-workers", type=int, default=1)
    p.add_argument("--query-workers", type=int, default=1)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--count", type=int, default=200)
    p.add_argument("--chunk", type=int, default=1400)
    p.add_argument("--cap", type=int, default=60000000)
    p.add_argument("--resume", action="store_true")
    p.add_argument(
        "--evidence-guidance",
        action="store_true",
        help="Suggest unread sources and review by focus",
    )
    p.add_argument(
        "--query-from",
        type=Path,
        help="Copy a verified indexed graph and run only retrieval, with a fresh budget",
    )
    p.add_argument(
        "--stop-after",
        type=int,
        help="Pause after this many questions in sample order, then resume the same run",
    )
    p.add_argument(
        "--repair-from",
        type=Path,
        help="Copy a full run, recover pending relations and evaluate retrieval",
    )
    p.add_argument(
        "--grade",
        action="store_true",
        help="Also grade answers with extra model calls (off by default)",
    )
    p.add_argument("--retry-failed", action="store_true")
    p.add_argument("--window", type=int, default=50000)
    args = p.parse_args()
    if args.query_from and args.repair_from:
        p.error("Choose a single baseline")
    if args.stop_after is not None and (args.stop_after < 1 or args.retry_failed):
        p.error("Expected a positive first-pass question count")
    if args.retry_failed and not args.resume:
        p.error("Use --resume with --retry-failed")
    if args.window < 50000:
        p.error("Window must accommodate the 50000 working budget")
    if (
        not args.model
        or not args.base_url
        or not os.getenv("MCS_API_KEY")
        or min(
            args.workers, args.resolve_workers, args.query_workers, args.chunk, args.count, args.cap
        )
        < 1
    ):
        p.error("Set MCS_API_KEY, endpoint, model and positive limits")
    docs, queries = MultiHopDataLoader().load()
    questions = random.Random(args.seed).sample(queries, args.count)
    folder = args.folder
    config = dict(
        ids=[q.query_id for q in questions],
        model=args.model,
        seed=args.seed,
        chunk=args.chunk,
        corpus=hashlib.sha256(repr(docs).encode()).hexdigest(),
        questions=hashlib.sha256(repr(questions).encode()).hexdigest(),
    )
    source_run = args.repair_from or args.query_from
    if source_run:
        baseline = read(source_run / "config.json")
        if any(baseline[k] != v for k, v in config.items()) or read(source_run / "report.json").get(
            "verified_articles"
        ) != len(docs):
            p.error("Expected a verified matching baseline")
        config["baseline" if args.repair_from else "query_from"] = str(source_run.resolve())
        if args.query_from:
            if read(source_run / "report.json").get("status") != "complete":
                p.error("Query-only runs require a completed baseline")
            config["window"] = args.window
    if args.evidence_guidance:
        config["evidence_guidance"] = True
    if args.resume:
        if read(folder / "config.json") != config:
            p.error("Mismatched resume configuration")
    else:
        folder.mkdir(parents=True)
        (folder / "cache").mkdir()
        (folder / "answers").mkdir()
        if source_run:
            import sqlite3
            from contextlib import closing

            source = (source_run / "graph.db").resolve().as_uri() + "?mode=ro"
            with (
                closing(sqlite3.connect(source, uri=True)) as db,
                closing(sqlite3.connect(folder / "graph.db")) as dst,
            ):
                db.backup(dst)
            write(
                folder / "usage.json",
                {"charged": read(source_run / "usage.json")["charged"] if args.repair_from else 0},
            )
        write(folder / "config.json", config)
    report = dict(
        status="building",
        pipeline="graph.ingest_documents + MemoryAgent",
        evidence_order="USED and inline citations",
        articles=len(docs),
        sample=dict(Counter(q.question_type for q in questions)),
        seed=args.seed,
        model=args.model,
        cap=args.cap,
        workers=args.workers,
        resolve_workers=args.resolve_workers,
        query_workers=args.query_workers,
        evidence_guidance=args.evidence_guidance,
    )
    output = folder
    if args.retry_failed:
        output, first, ids = retry_output(folder, questions, args.window, grade_answers=args.grade)
        report = {**first, **report, "retried_ids": ids, "first_pass_usage": first["usage"]}
    report.update(window=args.window, working=50000, answer_grading=args.grade)
    for key in (
        "metrics",
        "ranked_used",
        "ranked_evidence",
        "ranked_docs",
        "evidence_retrieval",
        "retrieval_summary",
        "source_diagnostics",
    ):
        report.pop(key, None)
    model = CappedModel(args)
    meter = CachedMeter(Embedding(timeout=60))
    traces = []
    agent = create_agent(
        str(folder / "graph.db"),
        citation_memory=False,
        llm=model,
        embedding=meter,
        budget=RequestBudget(window=args.window, output=8192, strict=False),
        on_trace=traces.append,
        max_turns=12,
        evidence_guidance=args.evidence_guidance,
    )
    try:
        if args.repair_from and not args.retry_failed:
            report["baseline_charge"] = read(args.repair_from / "usage.json")["charged"]
            report["baseline_quarantined"] = read(args.repair_from / "report.json").get(
                "quarantined"
            )
            # During supplements, resolve against supplied entity IDs, aliases and matching
            # participant sets. Rebuild all dirty vectors before read-only evaluation.
            agent.memory.index.encoder = None
            try:
                repair(agent.memory, folder, args.workers, report, model)
            finally:
                agent.memory.index.encoder = meter
        if args.query_from:
            baseline_report = read(source_run / "report.json")
            report.update(
                verified_articles=len(docs),
                graph=baseline_report["graph"],
                query_from=str(source_run),
            )
        if not args.retry_failed and not args.query_from:
            build(agent.memory, docs, args, report)
        elif agent.memory.store.rows("SELECT 1 FROM vector_jobs LIMIT 1"):
            raise RuntimeError("Evaluation requires the original indexed graph")
        report["status"] = "evaluating"
        save(output, report)
        evaluate(agent, traces, questions[: args.stop_after], output, report, model)
        if args.stop_after and args.stop_after < len(questions):
            report["status"] = "paused"
            return
        if args.grade:
            grade(agent.memory, output, questions, args.workers, report, model)
        report["status"] = "complete"
    except Exception as exc:
        report.update(failed_at=report["status"], status="failed", error=type(exc).__name__)
        raise
    finally:
        report.update(usage=dict(model.counts), last_session_embedding=meter.usage())
        save(output, report)
        agent.memory.shutdown()


if __name__ == "__main__":
    main()
