"""Recompute candidate-only rankings and paired deltas without changing traces."""

import argparse
import random
import sqlite3
from contextlib import closing
from functools import partial
from pathlib import Path
from statistics import mean

from mcs.core.checkpoint import read, write
from mcs.core.provenance import verified_span
from mcs.core.ranking import rank_observations, rerank_graph_sources

from .metrics import aggregate_metrics, recall_at_k


def _valid_spans(rows, spans):
    """Re-verify persisted coordinates before allowing them to affect ranking."""
    valid = []
    rejected = 0
    store = type("ReplayStore", (), {"rows": staticmethod(rows)})()
    for span in spans:
        try:
            ok = isinstance(span, dict) and verified_span(store, span) is not None
        except (KeyError, TypeError, ValueError, IndexError):
            ok = False
        if ok:
            valid.append(span)
        else:
            rejected += 1
    return valid, rejected


def replay(db, row):
    def rows(sql, *args):
        return list(db.execute(sql, args))

    observations = {}
    rejected = 0
    for ref, record in row["observations"].items():
        spans, invalid = _valid_spans(rows, record.get("spans", []))
        observations[ref] = {**record, "spans": spans}
        rejected += invalid
    ranked = rank_observations(
        partial(rerank_graph_sources, rows),
        row["question"],
        row["ranked_docs"],
        observations,
        row["evidence"],
    )
    if set(ranked) != set(row["ranked_docs"]) or len(ranked) != len(row["ranked_docs"]):
        raise ValueError("Candidate set changed")
    # In-memory diagnostic only: replay never rewrites historical answer files.
    row["replay_validation"] = {"schema": 1, "rejected_spans": rejected}
    return ranked


def historical_order(db, row, sources):
    """Old traces lack node observations. Use only their saved candidates and cited spans."""
    if "observations" in row:
        return replay(db, row)
    if any(doc not in sources for doc in row["ranked_docs"]):
        raise ValueError("Missing or ambiguous historical document")

    def rows(sql, *args):
        return list(db.execute(sql, args))

    spans, rejected = _valid_spans(rows, row["source_spans"])
    ids = [sources[doc] for doc in row["ranked_docs"]]
    ids.extend(span["source"] for span in spans)
    ranked = rerank_graph_sources(
        rows,
        row["question"],
        row["ranked_docs"],
        ids,
        spans,
    )
    row["replay_validation"] = {"schema": 1, "rejected_spans": rejected}
    return ranked


def paired(pairs, before, after):
    """Bootstrap query pairs, excluding questions without supporting documents."""

    def compare(metric):
        diffs = [
            metric(b[after], set(b["gold"])) - metric(a[before], set(a["gold"]))
            for a, b in pairs
            if b["gold"] and b["type"] != "null_query"
        ]
        if not diffs:
            return {}
        rng = random.Random(42)
        samples = sorted(sum(rng.choices(diffs, k=len(diffs))) / len(diffs) for _ in range(5000))
        return dict(
            n=len(diffs),
            delta=mean(diffs),
            better=sum(v > 0 for v in diffs),
            worse=sum(v < 0 for v in diffs),
            unchanged=diffs.count(0),
            ci95=[samples[124], samples[4874]],
        )

    return dict(
        recall=compare(lambda r, g: recall_at_k(r, g, 10)),
        all_hit=compare(lambda r, g: int(g.issubset(r[:10]))),
    )


def compare(folder, baseline, split=0):
    ids = read(folder / "config.json")["ids"]
    if not 0 <= split < len(ids) or len(set(ids)) != len(ids):
        raise ValueError("Expected unique questions and nonempty evaluation split")
    pairs = []
    uri = (folder / "graph.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        sources = dict(
            db.execute("""SELECT doc,min(id) FROM documents
                               GROUP BY doc HAVING count(DISTINCT universe)=1""")
        )
        for key in ids:
            old, new = [read(root / "answers" / (key + ".json")) for root in (baseline, folder)]
            if new["id"] != key or any(
                old[k] != new[k] for k in ("id", "type", "question", "gold")
            ):
                raise ValueError("Mismatched query: " + key)
            ranked = replay(db, new)
            if "ranked_evidence" in new and ranked != new["ranked_evidence"]:
                raise ValueError("Ranking drift: " + key)
            prior = historical_order(db, old, sources)
            pairs.append((dict(old, ranked_evidence=prior), dict(new, ranked_evidence=ranked)))
    result = {"split": split, "rankings": {b["id"]: b["ranked_evidence"] for _, b in pairs}}
    groups = {"all": pairs}
    if split:
        groups.update(development=pairs[:split], validation=pairs[split:])
    for label, group in groups.items():

        def metrics(index, key, group=group):
            return aggregate_metrics(
                [dict(p[index], ranked=p[index][key]) for p in group], [2, 4, 5, 10]
            )

        result[label] = dict(
            previous=metrics(0, "ranked_used"),
            previous_evidence=metrics(0, "ranked_evidence"),
            same_order_change=paired(group, "ranked_evidence", "ranked_evidence"),
            used=metrics(1, "ranked_used"),
            evidence=metrics(1, "ranked_evidence"),
            cited=metrics(1, "ranked"),
            vs_previous=paired(group, "ranked_used", "ranked_evidence"),
            vs_used=paired([(b, b) for _, b in group], "ranked_used", "ranked_evidence"),
            cited_change=paired(group, "ranked", "ranked"),
        )
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("baseline", type=Path)
    p.add_argument(
        "--split", type=int, default=0, help="Number of initial questions used for development"
    )
    args = p.parse_args()
    result = compare(args.folder, args.baseline, args.split)
    write(args.folder / "replay.json", result)
    print(result["all"]["evidence"]["overall"])


if __name__ == "__main__":
    main()
