"""Paired, offline attribution of document recall changes using frozen traces."""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from mcs.core.checkpoint import read

from .replay_sources import replay


def load_run(folder):
    data = {}
    with closing(
        sqlite3.connect((folder / "graph.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        for key in read(folder / "config.json")["ids"]:
            a = read(folder / "answers" / f"{key}.json")
            if not a["gold"]:
                continue
            ranked = replay(db, a)
            if a["replay_validation"]["rejected_spans"]:
                raise ValueError("Invalid historical span")
            data[key] = dict(
                gold=a["gold"],
                kind=a["type"],
                question=a["question"],
                ranked=ranked,
                unpin=replay(db, dict(a, evidence={})),
                used=a["ranked_used"],
                read=a["read_docs"],
                cited=a["ranked"],
            )
    return data


def stage(order, doc, k):
    if doc not in order:
        return "absent"
    return "hit" if order.index(doc) < k else "below"


def compare(old, new, k=10):
    if old.keys() != new.keys():
        raise ValueError("Question sets differ")
    out = {}
    for kind in ["all", *sorted({a["kind"] for a in old.values()})]:
        counts = Counter()
        old_sum, new_sum = Counter(), Counter()
        for key, a in old.items():
            b = new[key]
            if any(a[f] != b[f] for f in ("gold", "question", "kind")):
                raise ValueError("Question or reference changed")
            if kind != "all" and a["kind"] != kind:
                continue
            counts["questions"] += 1
            gold = set(a["gold"])
            for d in gold:
                left, right = (stage(r["ranked"], d, k) for r in (a, b))
                if (left == "hit") != (right == "hit"):
                    counts[left + "->" + right] += 1
                    if left == "hit":
                        for metric in ("read", "cited"):
                            counts["lost_still_" + metric] += int(d in b[metric])
            for r, scores in ((a, old_sum), (b, new_sum)):
                for mode in ("ranked", "unpin", "used", "candidate"):
                    docs = r["ranked"] if mode == "candidate" else r[mode][:k]
                    scores[mode] += len(gold.intersection(docs)) / len(gold)
        n = counts["questions"]
        if n:
            out[kind] = dict(
                counts=counts,
                old_pct={key: round(100 * v / n, 4) for key, v in old_sum.items()},
                new_pct={key: round(100 * v / n, 4) for key, v in new_sum.items()},
                delta_pp={
                    key: round(100 * (new_sum[key] - v) / n, 4) for key, v in old_sum.items()
                },
            )
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("old", type=Path)
    p.add_argument("new", type=Path)
    args = p.parse_args()
    print(json.dumps(compare(load_run(args.old), load_run(args.new)), indent=2))
