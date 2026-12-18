"""Checkpointed full-corpus run. Only extraction is speculative. Resolve and write in corpus order."""

import argparse
import hashlib
import json
import os
import random
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

from mcs import Embedding, RequestBudget, create_agent
from mcs.core.ingest import EXTRACT, RESOLVE, ranges, validate
from mcs.core.provenance import manifest
from mcs.core.request_budget import BudgetError, request_scope
from mcs.stores.graph_store import REALITY
from mcs_agent.llms import OpenAIAgentLLM

from .data import MultiHopDataLoader
from .graph_eval import Meter, replace_checkpoint, save
from .graph_metrics import chunk_baseline, score, snapshot


def write(path, value):
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    replace_checkpoint(tmp, path)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


class CappedModel(OpenAIAgentLLM):
    """Reserve a window before a call and settle with provider usage. Keep unknown charges."""

    def __init__(self, args):
        super().__init__(args.model, os.environ["MCS_API_KEY"], args.base_url, thinking="disabled")
        self.lock = threading.Lock()
        self.path = args.folder / "usage.json"
        self.counts = Counter(read(self.path)) if self.path.exists() else Counter()
        self.cap = args.cap
        self.blocked = False

    def chat(self, messages, tools):
        system = messages[0]["content"]
        kind = "extract" if system == EXTRACT else "resolve" if system == RESOLVE else "query"
        for attempt in range(5):
            with self.lock:
                if self.blocked or self.counts["charged"] + 50000 > self.cap:
                    self.blocked = True
                    raise BudgetError("Global budget exhausted or endpoint unavailable")
                self.counts["charged"] += 50000
                self.counts["attempts"] += 1
                write(self.path, self.counts)
            try:
                result = super().chat(messages, tools)
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                with self.lock:
                    if isinstance(exc, BudgetError) or status in (400, 401, 402, 403, 404, 429):
                        self.counts["charged"] -= 50000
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
                    self.counts["charged"] += usage.prompt_tokens + usage.completion_tokens - 50000
                    self.counts[kind + "_input"] += usage.prompt_tokens
                    self.counts[kind + "_output"] += usage.completion_tokens
                    self.counts[kind + "_reasoning"] += usage.reasoning_tokens or 0
                write(self.path, self.counts)
            return result


def isolate_invalid(text, data):
    """Quarantine unsupported claims and their dependents, never relax source validation."""
    accepted = {"entities": [], "facts": [], "events": []}
    rejected = []
    for section in accepted:
        items = data.get(section)
        if not isinstance(items, list):
            raise ValueError("Incomplete extraction")
        for item in items:
            accepted[section].append(item)
            try:
                validate(text, accepted)
                if section == "entities" and (
                    not all(isinstance(a, str) for a in item.get("aliases", []))
                    or not isinstance(item.get("description") or "", str)
                ):
                    raise ValueError("Invalid identity")
                if not isinstance(item.get("anchor") or "", str):
                    raise ValueError("Invalid anchor")
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
                accepted[section].pop()
                rejected.append(dict(section=section, item=item, error=str(exc)[:120]))
    if rejected:
        accepted["rejected"] = rejected
    return accepted


def extract(writer, text, path):
    if path.exists():
        result = read(path)
        validate(text, result)
        return result
    prompt = text
    best = None
    for attempt in range(4):
        try:
            with request_scope(writer.budget):
                data = writer.ask(EXTRACT, prompt)
            result = isolate_invalid(text, data)
            if result.get("rejected"):
                if best is None or len(result["rejected"]) < len(best["rejected"]):
                    best = result
                if attempt < 1 or not best["entities"] and attempt < 3:
                    raise ValueError("Invalid evidence")
                result = best
            validate(text, result)
            write(path, result)
            return result
        except BudgetError:
            raise
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            if attempt == 3:
                if best is None:
                    raise
                write(path, best)
                return best
            prompt = f"重新抽取。上次未通过校验 ({type(exc).__name__})。只输出合法 JSON；quote 从原文连续复制，time 必须出现在自己的 quote 中。所有 refs 必须已声明。原文如下：\n{text}"


def build(g, docs, args, report):
    folder = args.folder
    jobs = []
    for d in docs:
        text = f"{d.title}\n{d.source} | {d.published_at}\n{d.body}"
        parts = list(ranges(text, args.chunk))
        original, doc = manifest(g.store, text, d.url, REALITY, None, parts)
        done = {k for (k,) in g.store.rows("SELECT chunk FROM documents WHERE doc=?", doc)}
        pos = 0
        for i, part in enumerate(parts):
            if str(i) not in done:
                jobs.append((part, doc, str(i), original, pos))
            pos += len(part)
    report["remaining"] = len(jobs)
    save(folder, report)
    with ThreadPoolExecutor(args.workers) as pool:
        pending = deque()
        for j in range(len(jobs) + args.workers * 2):
            if j < len(jobs):
                part = jobs[j][0]
                path = folder / "cache" / (hashlib.sha256(part.encode()).hexdigest() + ".json")
                pending.append(pool.submit(extract, g.writer, part, path))
            if j < args.workers * 2:
                continue
            part, doc, chunk, original, pos = jobs[j - args.workers * 2]
            data = pending.popleft().result()
            if data.get("rejected"):
                folder.joinpath("quarantine").mkdir(exist_ok=True)
                write(
                    folder / "quarantine" / f"{original}-{chunk}.json",
                    dict(doc=doc, chunk=chunk, rejected=data["rejected"]),
                )
            g.ingest(part, doc=doc, chunk=chunk, location=(original, pos), data=data)
            report["remaining"] -= 1
            report["last_doc"] = doc
            report["last_chunk"] = chunk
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
    for d in docs:
        body = "".join(
            r[0]
            for r in g.store.rows(
                "SELECT body FROM documents WHERE doc=? ORDER BY cast(chunk AS INTEGER)", d.url
            )
        )
        if body != f"{d.title}\n{d.source} | {d.published_at}\n{d.body}":
            raise ValueError("Article reconstruction failed")
    report["verified_articles"] = len(docs)
    report["quarantined"] = dict(
        Counter(
            item["section"]
            for path in (folder / "quarantine").glob("*.json")
            for item in read(path)["rejected"]
        )
    )
    g.index.refresh(10000)
    if g.store.rows("SELECT 1 FROM vector_jobs LIMIT 1"):
        raise RuntimeError("Index not ready")
    report["graph"] = snapshot(g)


def evaluate(agent, traces, questions, folder, report, model):
    results = []
    for q in questions:
        path = folder / "answers" / (q.query_id + ".json")
        if not path.exists():
            traces.clear()
            start = time.perf_counter()
            reply = agent.chat(
                q.query
                + "\nVerify each relevant article by calling read_source on its original S source ID. Return only a short answer in English followed by [R#] citations. If the sources do not establish the answer, return Insufficient information."
            )
            if model.blocked:
                raise BudgetError("Global budget or endpoint failure")
            result = score(agent.memory, q, reply, traces[-1])
            result["seconds"] = time.perf_counter() - start
            ranks = chunk_baseline(agent.memory, q)
            result["gold_chunk_ranks_at_5"] = ranks
            result["chunk_recall_at_5"] = (
                mean(rank is not None for rank in ranks) if ranks else None
            )
            write(path, result)
        results.append(read(path))
        report.update(
            answered=len(results),
            usage=read(folder / "usage.json"),
            terminations=dict(Counter(r["termination"] for r in results)),
        )
        report["metrics"] = {}
        for t in ["all", *sorted(set(r["type"] for r in results))]:
            group = [r for r in results if t == "all" or r["type"] == t]
            stats = report["metrics"][t] = dict(n=len(group))
            for key in (
                "exact",
                "cited_recall",
                "cited_sentence_recall",
                "gold_span_coverage",
                "chunk_recall_at_5",
                "seconds",
            ):
                values = [r[key] for r in group if r[key] is not None]
                stats[key] = mean(values) if values else None
        save(folder, report)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--model", default=os.getenv("MCS_MODEL"))
    p.add_argument("--base-url", default=os.getenv("MCS_BASE_URL"))
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--count", type=int, default=200)
    p.add_argument("--chunk", type=int, default=1400)
    p.add_argument("--cap", type=int, default=60000000)
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    if (
        not args.model
        or not args.base_url
        or not os.getenv("MCS_API_KEY")
        or min(args.workers, args.chunk, args.count, args.cap) < 1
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
    if args.resume:
        if read(folder / "config.json") != config:
            p.error("Mismatched resume configuration")
    else:
        folder.mkdir(parents=True)
        (folder / "cache").mkdir()
        (folder / "answers").mkdir()
        write(folder / "config.json", config)
    report = dict(
        status="building",
        articles=len(docs),
        sample=dict(Counter(q.question_type for q in questions)),
        seed=args.seed,
        model=args.model,
        cap=args.cap,
    )
    model = CappedModel(args)
    meter = Meter(Embedding(timeout=60))
    traces = []
    agent = create_agent(
        str(folder / "graph.db"),
        llm=model,
        embedding=meter,
        budget=RequestBudget(output=8192, strict=False),
        on_trace=traces.append,
        max_turns=12,
    )
    try:
        build(agent.memory, docs, args, report)
        report["status"] = "evaluating"
        save(folder, report)
        evaluate(agent, traces, questions, folder, report, model)
        report["status"] = "complete"
    except Exception as exc:
        report.update(failed_at=report["status"], status="failed", error=type(exc).__name__)
        raise
    finally:
        report.update(usage=dict(model.counts), last_session_embedding=meter.usage())
        save(folder, report)
        agent.memory.shutdown()


if __name__ == "__main__":
    main()
