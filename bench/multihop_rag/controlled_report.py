"""Summarize matched retrieval trials and audit event coverage without model calls."""

import argparse
import json
from pathlib import Path
from statistics import mean, median

from mcs import Graph
from mcs.core.checkpoint import read
from mcs.stores.graph_store import REALITY

from .metrics import recall_at_k
from .replay_sources import paired


def event_check(g):
    rows = g.store.rows(
        """SELECT r.obj,count(*) FROM event_refs r JOIN active_events e ON r.event=e.id
        JOIN nodes n ON n.id=r.obj WHERE n.kind='entity' AND e.universe=? AND e.clock='calendar'
        GROUP BY r.obj HAVING count(*)>5 ORDER BY r.obj""",
        REALITY,
    )
    results = []
    for key, n in rows:
        pages = [g.store.timeline(REALITY, [key], limit=20, offset=i) for i in range(0, n, 20)]
        ids = {r["id"] for page in pages for r in page}
        if len(ids) != n:
            raise ValueError("Incomplete calendar pagination")
        samples = [{r["id"] for r in g.store.sample_events(key)} for _ in range(10)]
        results.append(
            (
                n,
                mean(len(ids & s) / n for s in samples),
                len(ids.intersection(set.union(*samples))) / n,
                len(pages[0]) / n,
            )
        )
    if not results:
        return dict(entities=0)
    return dict(
        entities=len(rows),
        max_events=max(n for _, n in rows),
        sample5=mean(r[1] for r in results),
        ten_samples_union=mean(r[2] for r in results),
        first_page=mean(r[3] for r in results),
        all_pages=1.0,
    )


def summarize(rows):
    return dict(
        n=len(rows),
        recall=mean(recall_at_k(r["ranked_evidence"], set(r["gold"]), 10) for r in rows),
        all10=sum(set(r["gold"]) <= set(r["ranked_evidence"][:10]) for r in rows),
        candidate=sum(set(r["gold"]) <= set(r["ranked_docs"]) for r in rows),
        read=sum(set(r["gold"]) <= set(r["read_docs"]) for r in rows),
        cited=sum(set(r["gold"]) <= set(r["ranked"]) for r in rows),
        p50=median(r["seconds"] for r in rows),
        tools={
            name: sum(bool(r["tools"].get(name)) for r in rows)
            for name in ("timeline", "events_for", "associate")
        },
    )


def analyze(folder):
    keys = read(folder / "config.json")["ids"]
    arms = {
        arm: [read(folder / arm / (key + ".json")) for key in keys]
        for arm in ("old", "rebuilt", "repeat", "maintained")
    }
    out = {}
    for name, rows in arms.items():
        pairs = list(zip(arms["rebuilt"], rows, strict=True))
        if not all(
            a["id"] == b["id"] == key and a["gold"] == b["gold"]
            for (a, b), key in zip(pairs, keys, strict=True)
        ):
            raise ValueError("Mismatched trial")
        out[name] = dict(
            all=summarize(rows),
            time=summarize([r for r in rows if r["type"] == "temporal_query"]),
            paired=paired(pairs, "ranked_evidence", "ranked_evidence")["recall"],
        )
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("--events", action="store_true")
    args = p.parse_args()
    if args.events:
        path = args.folder / "rebuilt.db"
        if not path.exists():
            p.error("Missing rebuilt.db")
        graph = Graph(str(path))
        try:
            print(json.dumps(event_check(graph)))
        finally:
            graph.shutdown()
    else:
        print(json.dumps(analyze(args.folder), indent=2))
