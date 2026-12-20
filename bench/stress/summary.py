"""Summarize completed waves without including source text or model responses."""

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path

from mcs.core.checkpoint import read


def summarize(folder):
    config = read(folder / "config.json")
    rows = []
    for wave in config["waves"]:
        report = read(folder / f"wave-{wave}.json")
        pre, post = report["before"], report["after"]
        answers = {}
        for phase in ("before", "after"):
            batch = report[phase + "_answers"]
            if len(batch) != min(wave, 4):
                raise ValueError(f"Incomplete answers at {wave}/{phase}")
            answers[phase] = dict(
                n=len(batch),
                **{
                    metric: sum(a[metric] for a in batch)
                    for metric in ("contains", "retrieved", "cited")
                },
                termination=Counter(a["termination"] for a in batch),
            )
        rows.append(
            dict(
                documents=post["counts"]["documents"],
                nodes=post["nodes"],
                events=post["counts"]["events"],
                pending=post["counts"]["pending"],
                rejected=report["ingest"]["rejected"],
                cuts=post["counts"]["cuts"],
                max_bytes=[pre["max_view_bytes"], post["max_view_bytes"]],
                over_target=round(post["over_limit_fraction"] * sum(post["nodes"].values())),
                invalid=post["invalid_edges"],
                unproved=post["unreachable_or_unproved"],
                preserved=pre["records"] == post["records"],
                restart=report["restart_ok"],
                answers=answers,
            )
        )
    db = sqlite3.connect((folder / "graph.db").resolve().as_uri() + "?mode=ro", uri=True)
    try:
        hops = Counter(len(json.loads(path)) - 1 for (path,) in db.execute("SELECT path FROM cuts"))
    finally:
        db.close()
    if sum(hops.values()) != rows[-1]["cuts"]:
        raise ValueError("Graph changed after final wave")
    return dict(waves=rows, route_lengths=hops, usage=read(folder / "usage.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    print(json.dumps(summarize(parser.parse_args().folder), indent=2))
