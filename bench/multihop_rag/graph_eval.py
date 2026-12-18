"""Evaluate the native graph using complete MultiHop-RAG articles."""

import argparse
import json
import os
import time
from pathlib import Path

from mcs import Embedding, RequestBudget, create_agent
from mcs.core.request_budget import request_scope

from .data import MultiHopDataLoader


def select(docs, queries, ids, distractors):
    by_url = {d.url: d for d in docs}
    by_id = {q.query_id: q for q in queries}
    if len(by_url) != len(docs) or len(set(ids)) != len(ids) or distractors < 0:
        raise ValueError("Invalid sample or duplicate document URL")
    selected = [by_id[k] for k in ids]
    urls = set()
    for q in selected:
        if any(
            e.url not in by_url or not e.fact or e.fact not in by_url[e.url].body
            for e in q.evidence_list
        ):
            raise ValueError(f"Gold sentence missing for {q.query_id}")
        refs = {e.url for e in q.evidence_list}
        if len(refs) < 2 or not refs <= by_url.keys() or q.question_type == "null_query":
            raise ValueError(f"Missing multi-document support for {q.query_id}")
        urls.update(refs)
    extras = sorted((d for d in docs if d.url not in urls), key=lambda d: (len(d.body), d.url))
    if distractors > len(extras):
        raise ValueError("Insufficient distractors")
    urls.update(d.url for d in extras[:distractors])
    return [d for d in docs if d.url in urls], selected


class Meter:
    def __init__(self, encoder):
        self.encoder = encoder
        self.fingerprint = encoder.fingerprint
        self.dim = encoder.dim
        self.calls = self.texts = self.errors = 0

    def encode(self, texts):
        self.calls += 1
        self.texts += len(texts)
        try:
            return self.encoder.encode(texts)
        except Exception:
            self.errors += 1
            raise

    def usage(self):
        return dict(calls=self.calls, texts=self.texts, errors=self.errors)


def replace_checkpoint(tmp, target):
    # Windows denies replacement while a reader briefly holds the destination.
    for attempt in range(12):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            if attempt == 11:
                raise
            time.sleep(min(0.01 * 2**attempt, 1))


def save(folder, report):
    path = folder / "report.tmp"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    replace_checkpoint(path, folder / "report.json")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--ids", nargs="+", default=["bc79ef6d08f6"])
    p.add_argument("--distractors", type=int, default=1)
    p.add_argument("--total", type=int, default=262144)
    p.add_argument("--chunk", type=int, default=1400)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--maintain", action="store_true")
    p.add_argument("--model", default=os.getenv("MCS_MODEL"))
    p.add_argument("--base-url", default=os.getenv("MCS_BASE_URL"))
    args = p.parse_args()
    if not args.model or not os.getenv("MCS_API_KEY") or not args.base_url:
        p.error("Set MCS_MODEL, MCS_BASE_URL and MCS_API_KEY")
    docs, questions = select(*MultiHopDataLoader().load(), args.ids, args.distractors)
    budget = RequestBudget(output=8192, total=args.total, strict=False)
    meter = Meter(Embedding(timeout=30))
    traces = []
    folder = args.folder
    previous = {}
    if args.resume:
        previous = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        if (
            previous.get("failed_at") != "building"
            or previous["status"] != "failed"
            or not (folder / "graph.db").is_file()
            or previous["corpus"] != [d.url for d in docs]
            or any(
                previous[k] != getattr(args, k) for k in ("model", "ids", "chunk", "distractors")
            )
        ):
            p.error("Resume requires a matching failed build")
        for k in ("calls", "texts", "errors"):
            setattr(meter, k, previous["embedding"][k])
    else:
        folder.mkdir(parents=True, exist_ok=False)
    agent = create_agent(
        str(folder / "graph.db"),
        model=args.model,
        provider="deepseek",
        thinking="disabled",
        base_url=args.base_url,
        api_key=os.environ["MCS_API_KEY"],
        embedding=meter,
        auto_split=False,
        budget=budget,
        on_trace=traces.append,
        max_turns=12,
    )
    g = agent.memory
    report = dict(
        status="building",
        model=args.model,
        ids=args.ids,
        distractors=args.distractors,
        chunk=args.chunk,
        total_limit=args.total,
        documents=[],
        corpus=[d.url for d in docs],
        write_calls=g.writer.metrics,
    )
    g.writer.metrics.extend(previous.get("write_calls", []))
    with request_scope(budget) as ledger:
        ledger.spent = previous.get("task_tokens", 0)
        try:
            for i, d in enumerate(docs):
                body = f"{d.title}\n{d.source} | {d.published_at}\n{d.body}"
                start = time.perf_counter()
                row = dict(title=d.title, url=d.url, chars=len(body), complete=False)
                if i < len(previous.get("documents", [])):
                    row["seconds"] = previous["documents"][i].get("seconds", 0)
                report["documents"].append(row)
                save(folder, report)
                try:
                    chunks = g.ingest_document(body, d.url, chunk_chars=args.chunk)
                    stored = "".join(
                        r[0]
                        for r in g.store.rows(
                            "SELECT body FROM documents WHERE doc=? ORDER BY CAST(chunk AS INTEGER)",
                            d.url,
                        )
                    )
                    if stored != body:
                        raise ValueError("Stored article differs from input")
                    row.update(complete=True, chunks=len(chunks))
                finally:
                    row["seconds"] = row.get("seconds", 0) + time.perf_counter() - start
                save(folder, report)
            g.index.refresh(1024)
            report.update(status="evaluating", build_embedding=meter.usage())
            from .graph_metrics import evaluate

            evaluate(agent, traces, questions, report, args.maintain, lambda: save(folder, report))
            report["status"] = "complete"
        except Exception as exc:
            report.update(failed_at=report["status"], status="failed", error=type(exc).__name__)
            raise
        finally:
            report.update(task_tokens=ledger.spent, embedding=meter.usage())
            save(folder, report)
            g.shutdown()


if __name__ == "__main__":
    main()
