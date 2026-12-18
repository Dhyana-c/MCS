"""Measure graph integrity, cost and cited MultiHop-RAG evidence."""

import json
import re
import time
from collections import Counter
from statistics import mean

from mcs.__main__ import token_breakdown

from .metrics import recall_at_k


def snapshot(g):
    rows = g.store.rows
    arcs = set(map(tuple, rows("SELECT src,dst FROM adjacency")))
    expected = {(f, e) for f, e in rows("SELECT fact,entity FROM fact_entities")}
    expected |= {(b, a) for a, b in expected}
    proofs = {}
    for src, dst, path in rows("SELECT src,dst,path FROM cuts"):
        route = json.loads(path)
        proofs[src, dst] = (
            route[0] == src
            and route[-1] == dst
            and all(pair in arcs for pair in zip(route, route[1:], strict=False))
        )
    missing = expected - arcs
    degree = Counter(a for a, b in arcs)
    nodes = rows("SELECT id,kind FROM nodes")
    sizes = [len(g.associate(k).encode()) for k, _ in nodes]
    return dict(
        nodes=dict(Counter(kind for _, kind in nodes)),
        counts={
            table: rows(f"SELECT count(*) FROM {table}")[0][0]
            for table in (
                "documents",
                "events",
                "pending",
                "evidence",
                "cuts",
                "vector_jobs",
                "vectors",
            )
        },
        hop_vectors=rows("SELECT count(*) FROM vectors WHERE hop IS NOT NULL")[0][0],
        directed_edges=len(arcs),
        invalid_edges=len(arcs - expected),
        unreachable_or_unproved=sum(not proofs.get(edge) for edge in missing),
        out_degree={
            kind: dict(Counter(degree[k] for k, t in nodes if t == kind))
            for kind in ("entity", "fact")
        },
        cross_doc_entities=rows("""SELECT count(*) FROM (
            SELECT n.id FROM nodes n JOIN evidence e ON e.obj=n.id
            JOIN documents d ON e.source=d.id WHERE n.kind='entity'
            GROUP BY n.id HAVING count(DISTINCT d.doc)>1)""")[0][0],
        pressure=len(g.pressure()),
        max_view_bytes=max(sizes, default=0),
        view_limit_bytes=g.view_bytes,
        over_limit_fraction=sum(x > g.view_bytes for x in sizes) / len(sizes) if sizes else None,
    )


def normalize(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def gold_spans(g, q):
    """Fraction of each gold sentence covered by stored fact/event quotations."""
    result = []
    for item in q.evidence_list:
        parts = []
        intervals = []
        offset = 0
        for key, body in g.store.rows(
            "SELECT id,body FROM documents WHERE doc=? ORDER BY CAST(chunk AS INTEGER)", item.url
        ):
            for start, end in g.store.rows(
                """SELECT e.start,e.end FROM evidence e
                LEFT JOIN nodes n ON n.id=e.obj LEFT JOIN events t ON t.id=e.obj
                WHERE e.source=? AND (n.kind='fact' OR t.id IS NOT NULL)""",
                key,
            ):
                intervals.append((offset + start, offset + end))
            parts.append(body)
            offset += len(body)
        article = "".join(parts)
        if not item.fact or item.fact not in article:
            raise ValueError("Missing gold sentence in stored article")
        mask = bytearray(len(article))
        for start, end in intervals:
            mask[start:end] = b"\x01" * (end - start)
        result.append(
            max(mean(mask[m.start() : m.end()]) for m in re.finditer(re.escape(item.fact), article))
        )
    return result


def chunk_baseline(g, q):
    """Single-shot hybrid retrieval, separate from the agent's tool calls."""
    preview = g.search(q.query, kind="chunk", limit=5)
    keys = re.findall(r"\[id:(S[\w-]+)\]", preview)
    ranked = [
        tuple(g.store.rows("SELECT doc,body FROM documents WHERE id=?", key)[0]) for key in keys
    ]
    return [
        next(
            (i for i, (url, body) in enumerate(ranked, 1) if url == e.url and e.fact in body), None
        )
        for e in q.evidence_list
    ]


def score(g, q, reply, trace):
    answer = re.sub(r"\[R\d+\]", "", reply).strip()
    gold = {e.url for e in q.evidence_list}
    cited = set()
    full = set()

    spans = []
    overlap = [0.0] * len(q.evidence_list)
    for text in trace.evidence.values():
        for key, excerpt in re.findall(r"\[id:(S[\w-]+)\] (.*?)(?=\n\[id:|\Z)", text, re.S):
            for url, chunk, body in g.store.rows(
                "SELECT doc,chunk,body FROM documents WHERE id=?", key
            ):
                prefix = f"{url}/{chunk} "
                if not excerpt.startswith(prefix):
                    continue
                excerpt = excerpt[len(prefix) :]
                excerpt = re.sub(r"\n\[next offset=\d+\]$", "", excerpt)
                pos = body.find(excerpt)
                if pos < 0 or not excerpt:
                    continue
                spans.append(dict(source=key, start=pos, end=pos + len(excerpt)))
                for i, e in enumerate(q.evidence_list):
                    if e.url != url or not e.fact:
                        continue
                    for hit in re.finditer(re.escape(e.fact), body):
                        common = min(pos + len(excerpt), hit.end()) - max(pos, hit.start())
                        overlap[i] = max(overlap[i], common / len(e.fact))
                cited.add(url)
                if body in excerpt:
                    full.add(url)

    coverage = gold_spans(g, q)
    return dict(
        source_spans=spans,
        best_cited_overlap=overlap,
        gold_span_coverage=mean(coverage) if coverage else None,
        span_by_evidence=coverage,
        cited_sentence_recall=overlap.count(1.0) / len(coverage) if coverage else None,
        tools=dict(Counter(c.tool_name for c in trace.tool_calls)),
        id=q.query_id,
        type=q.question_type,
        question=q.query,
        expected=q.answer,
        reply=reply,
        termination=trace.termination,
        rounds=token_breakdown(trace),
        exact=trace.termination in ("implicit", "finalized")
        and bool(normalize(q.answer))
        and normalize(answer) == normalize(q.answer),
        gold=sorted(gold),
        cited=sorted(cited),
        full_chunks_from=sorted(full),
        cited_recall=recall_at_k(sorted(cited), gold, len(cited)) if gold else None,
        full_chunk_recall=len(full & gold) / len(gold) if gold else None,
    )


def evaluate(agent, traces, questions, report, maintain, save):
    g = agent.memory

    def run(stage):
        report["status"] = stage
        results = []
        data = report[stage] = dict(graph=snapshot(g), answers=results)
        save()
        for q in questions:
            traces.clear()
            start = time.perf_counter()
            reply = agent.chat(
                q.query
                + "\nVerify each relevant article by calling read_source on its original S source ID. Cite the full chunks containing the supporting statements. Return only the short answer in English followed by [R#] citations to the original sources."
            )
            result = score(g, q, reply, traces[-1])
            result["seconds"] = time.perf_counter() - start
            ranks = chunk_baseline(g, q)
            result["gold_chunk_ranks_at_5"] = ranks
            result["chunk_recall_at_5"] = mean(rank is not None for rank in ranks)
            results.append(result)
            save()
        data["mean"] = {
            k: mean(r[k] for r in results)
            for k in (
                "exact",
                "chunk_recall_at_5",
                "gold_span_coverage",
                "cited_sentence_recall",
                "cited_recall",
                "full_chunk_recall",
            )
        }

    run("before")
    if maintain:
        report["status"] = "maintenance"
        start = time.perf_counter()
        plans = g.maintain(apply=True)
        g.index.refresh(1024)
        report["maintenance"] = dict(
            centers=plans,
            seconds=time.perf_counter() - start,
            relieved_fraction=mean(not p["needs_split"] for p in plans.values()) if plans else None,
        )
        if any(p["cuts"] for p in plans.values()):
            run("after")
    calls = g.writer.metrics
    report["write_stages"] = dict(Counter(c["stage"] for c in calls))
    chars = sum(d["chars"] for d in report["documents"])
    report["build_per_10k_chars"] = {
        k: sum(c[k] for c in calls if c["stage"] != "compact") * 10000 / chars
        if all(c[k] is not None for c in calls if c["stage"] != "compact")
        else None
        for k in ("input", "output", "visible", "reasoning")
    }
