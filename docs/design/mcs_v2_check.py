"""Offline design checks for MCS v2. No MCS imports, writes or model calls."""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict, deque
from contextlib import closing
from math import ceil
from pathlib import Path


def audit(db, corpus):
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        types = dict(conn.execute("SELECT id, node_class FROM nodes"))
        neighbors = defaultdict(set)
        counts = Counter()
        for a, b, kind in conn.execute("SELECT source_id,target_id,type FROM edges"):
            pair = {types[a], types[b]}
            if kind == "关联" and pair == {"概念", "事实"}:
                neighbors[a].add(b)
                neighbors[b].add(a)
                counts["entity_fact_rows"] += 1
            elif kind == "关联" and pair == {"概念"}:
                counts["entity_entity_rows"] += 1
            elif kind == "关联" and pair == {"事实"}:
                counts["fact_fact_rows"] += 1
        print("Node counts", dict(Counter(types.values())))
        print("Core association rows", dict(counts))
        for kind in ["概念", "事实"]:
            degrees = [len(neighbors[n]) for n, k in types.items() if k == kind]
            print(
                kind,
                "degree 0 / 1 / 2 / 3+",
                [degrees.count(i) for i in range(3)] + [sum(x >= 3 for x in degrees)],
            )
        if corpus:
            source = set()
            for d in json.loads(corpus.read_text(encoding="utf-8")):
                title = d["title"]
                text = f"{title}: {(d.get('body') or '').strip()}".strip()
                source.add((title, hashlib.sha256(text.encode()).hexdigest()))
            stored = set(conn.execute("SELECT doc_id,content_hash FROM document_chunks"))
            print(
                "Whole-doc hash matches / stored / corpus",
                len(source & stored),
                len(stored),
                len(source),
            )


def simulate(n, k):
    """Compare reusing department facts with introducing them from evidence."""
    if not 1 <= k <= n:
        raise ValueError("Require 1 <= groups <= employees")
    graph = defaultdict(set)

    def link(a, b):
        assert a[0] != b[0]
        graph[a].add(b)
        graph[b].add(a)

    def distances():
        queue = deque(["Ecorp"])
        dist = {"Ecorp": 0}
        while queue:
            node = queue.popleft()
            for dst in graph[node]:
                if dst not in dist:
                    dist[dst] = dist[node] + 1
                    queue.append(dst)
        return dist

    def size():
        return len(graph), sum(map(len, graph.values())), len(graph["Ecorp"])

    for i in range(n):
        link(f"E{i}", f"Fjob{i}")
        link(f"Fjob{i}", "Ecorp")
    print("Nodes, directed arcs, company fanout")
    print("original", size())
    for j in range(k):
        link(f"Ed{j}", f"Forg{j}")
        link(f"Forg{j}", "Ecorp")
    for i in range(n):
        link(f"E{i}", f"Fmember{i}")
        link(f"Fmember{i}", f"Ed{i % k}")
    print("with supported departments", size())
    for i in range(n):
        graph["Ecorp"].remove(f"Fjob{i}")
    dist = distances()
    for i in range(n):
        assert f"Fjob{i}" in graph[f"E{i}"] and "Ecorp" in graph[f"Fjob{i}"]
        assert dist[f"E{i}"] == 4 and dist[f"Fjob{i}"] == 5
    print("compressed", size(), "max directed distance", max(dist.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--corpus", type=Path)
    parser.add_argument("--employees", type=int, default=1000)
    parser.add_argument("--groups", type=int, default=20)
    parser.add_argument("--chunks", type=int, default=1000)
    parser.add_argument("--ambiguous", type=int, default=400)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--plans", type=int, default=20)
    parser.add_argument("--input-price", type=float, help="per million input tokens")
    parser.add_argument("--output-price", type=float, help="per million output tokens")
    args = parser.parse_args()
    if args.batch < 1 or min(args.chunks, args.ambiguous, args.plans) < 0:
        parser.error("Invalid workload")
    if args.db:
        audit(args.db, args.corpus)
    simulate(args.employees, args.groups)
    batches = ceil(args.ambiguous / args.batch)
    # Illustrative prompt sizes, not historical measurements.
    for name, calls, tin, tout in [
        ("fixed", 2 * args.chunks, 4200 * args.chunks, 700 * args.chunks),
        (
            "gated",
            args.chunks + batches + args.plans,
            1800 * args.chunks + 2400 * batches + 3000 * args.plans,
            500 * args.chunks + 200 * batches + 400 * args.plans,
        ),
    ]:
        print(name, "calls / input / output", calls, tin, tout)
        if args.input_price is not None and args.output_price is not None:
            print("Model cost", (tin * args.input_price + tout * args.output_price) / 1e6)


if __name__ == "__main__":
    main()
