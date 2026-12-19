"""Read-only graph coverage diagnostics. No model, encoder, or answer files required."""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from statistics import mean

from mcs.core.checkpoint import read, write
from mcs.diagnostics.graph_quality import diagnose_evidence, participant_index

from .data import MultiHopDataLoader
from .graph_metrics import article_evidence, sentence_support


def connected(groups):
    """Are all evidence groups linked through shared participant IDs?"""
    if not groups or not all(groups):
        return False
    reached = set(groups[0])
    remaining = list(groups[1:])
    while remaining:
        for i, group in enumerate(remaining):
            if reached.intersection(group):
                reached.update(remaining.pop(i))
                break
        else:
            return False
    return True


def quality(db, questions):
    def rows(sql, *params):
        return db.execute(sql, params)

    participants = participant_index(db)
    cache = {}
    results = []
    for q in questions:
        if not q.evidence_list or q.question_type == "null_query":
            continue
        groups = []
        scores = []
        kinds = Counter()
        for e in q.evidence_list:
            if e.url not in cache:
                cache[e.url] = article_evidence(rows, e.url)
            score, objects = sentence_support(cache[e.url], e.fact)
            scores.append(score)
            ids = set()
            for obj, kind in objects.items():
                if kind == "entity":
                    ids.add(obj)
                else:
                    ids.update(participants[obj])
            groups.append(ids)
            kinds.update(set(objects.values()))
        results.append(
            dict(
                id=q.query_id,
                type=q.question_type,
                sentences=len(scores),
                coverage=mean(scores),
                entity_mentions=kinds["entity"],
                facts=kinds["fact"],
                events=kinds["event"],
                linked=connected(groups),
                full=all(score == 1 for score in scores),
            )
        )
    summary = {}
    for t in ["all", *sorted({r["type"] for r in results})]:
        group = [r for r in results if t == "all" or t == r["type"]]
        if group:
            summary[t] = dict(
                n=len(group),
                mean_coverage=mean(r["coverage"] for r in group),
                **{
                    k: sum(r[k] for r in group)
                    for k in ("sentences", "entity_mentions", "facts", "events", "linked", "full")
                },
            )
    return dict(
        **diagnose_evidence(db, participants),
        summary=summary,
        questions=results,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    config = read(args.folder / "config.json")
    _, questions = MultiHopDataLoader().load()
    by_id = {q.query_id: q for q in questions}
    sample = [by_id[k] for k in config["ids"]]
    with closing(
        sqlite3.connect((args.folder / "graph.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        result = quality(db, sample)
    write(args.folder / "graph_quality.json", result)
    print(json.dumps({k: v for k, v in result.items() if k != "questions"}))


if __name__ == "__main__":
    main()
