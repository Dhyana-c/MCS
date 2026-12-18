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
                    # Preserve the source for retrieval, without asserting any claims.
                    best = dict(
                        entities=[],
                        facts=[],
                        events=[],
                        rejected=[
                            dict(section="unparsed_chunk", error=type(exc).__name__, attempts=4)
                        ],
                    )
                write(path, best)
                return best
            prompt = f"重新抽取。上次未通过校验 ({type(exc).__name__})。只输出合法 JSON；quote 从原文连续复制，time 必须出现在自己的 quote 中。所有 refs 必须已声明。原文如下：\n{text}"


def batches(jobs, width):
    """At most one chunk per article per wave, preserving order inside the article."""
    docs = {}
    for job in jobs:
        docs.setdefault(job[1], deque()).append(job)
    active = deque(docs.values())
    while active:
        queues = [active.popleft() for _ in range(min(width, len(active)))]
        yield [q.popleft() for q in queues]
        active.extendleft(q for q in reversed(queues) if q)


def speculate(writer, future):
    data = future.result()
    memo = {}
    with request_scope(writer.budget), writer.reuse_decisions(memo):
        writer.resolve(data, REALITY)
    return data, memo


def prepared(g, jobs, folder, workers, width):
    waves = iter(batches(jobs, width))
    with ThreadPoolExecutor(workers) as reads, ThreadPoolExecutor(width) as choices:
        waiting = deque()
        while True:
            while len(waiting) * width < max(workers * 4, width * 3):
                wave = next(waves, None)
                if not wave:
                    break
                items = []
                for job in wave:
                    part = job[0]
                    path = folder / "cache" / (hashlib.sha256(part.encode()).hexdigest() + ".json")
                    items.append((job, reads.submit(extract, g.writer, part, path)))
                waiting.append(items)
            if not waiting:
                return
            items = waiting.popleft()
            if len(items) == 1:
                job, future = items[0]
                yield job, future.result(), {}
                continue
            # No graph writes until the whole read-only wave has finished.
            futures = [choices.submit(speculate, g.writer, f) for _, f in items]
            ready = [f.result() for f in futures]
            for (job, _), (data, memo) in zip(items, ready, strict=True):
                yield job, data, memo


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
    width = getattr(args, "resolve_workers", 1)
    if width > 1 and g.index.encoder:
        missing = g.store.rows(
            """SELECT j.obj FROM vector_jobs j JOIN nodes n ON n.id=j.obj
            LEFT JOIN vectors v ON v.obj=j.obj AND v.model=? WHERE v.obj IS NULL""",
            g.index.encoder.fingerprint,
        )
        g.index.prepare_centers([k for (k,) in missing])
    for (part, doc, chunk, original, pos), data, memo in prepared(
        g, jobs, folder, args.workers, width
    ):
        if data.get("rejected"):
            folder.joinpath("quarantine").mkdir(exist_ok=True)
            write(
                folder / "quarantine" / f"{original}-{chunk}.json",
                dict(doc=doc, chunk=chunk, rejected=data["rejected"]),
            )
        with g.writer.reuse_decisions(memo):
            g.ingest(
                part,
                doc=doc,
                chunk=chunk,
                location=(original, pos),
                data=data,
                defer_neighborhoods=width > 1,
            )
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
    if width > 1 and g.index.encoder:
        report["status"] = "indexing"
        save(folder, report)
        g.index.refresh(10000, batch_size=256)
    else:
        g.index.refresh(10000)
    if g.store.rows("SELECT 1 FROM vector_jobs LIMIT 1"):
        raise RuntimeError("Index not ready")
    report["status"] = "checking"
    save(folder, report)
    report["graph"] = snapshot(g)


def evaluate(agent, traces, questions, folder, report, model):
    import copy

    width = report.get("query_workers", 1)

    def answer(q):
        path = folder / "answers" / (q.query_id + ".json")
        if not path.exists():
            local = copy.copy(agent)
            local_traces = []
            local.on_trace = local_traces.append if width > 1 else traces.append
            if width == 1:
                traces.clear()
                local_traces = traces
            start = time.perf_counter()
            reply = local.chat(
                q.query
                + "\nVerify each relevant article by calling read_source on its original S source ID. Return only a short answer in English followed by [R#] citations. If the sources do not establish the answer, return Insufficient information."
            )
            if model.blocked:
                raise BudgetError("Global budget or endpoint failure")
            result = score(agent.memory, q, reply, local_traces[-1])
            result["seconds"] = time.perf_counter() - start
            ranks = chunk_baseline(agent.memory, q)
            result["gold_chunk_ranks_at_5"] = ranks
            result["chunk_recall_at_5"] = (
                mean(rank is not None for rank in ranks) if ranks else None
            )
            write(path, result)
        return read(path)

    results = []
    with ThreadPoolExecutor(width) as pool:
        for result in pool.map(answer, questions):
            results.append(result)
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
    p.add_argument("--resolve-workers", type=int, default=1)
    p.add_argument("--query-workers", type=int, default=1)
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
        workers=args.workers,
        resolve_workers=args.resolve_workers,
        query_workers=args.query_workers,
    )
    model = CappedModel(args)
    meter = CachedMeter(Embedding(timeout=60))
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
