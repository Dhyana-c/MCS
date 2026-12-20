"""Apply bounded product maintenance to budget refusals on an isolated backup."""

import argparse
import json
from pathlib import Path

from bench.multihop_rag.full_eval import CappedModel
from mcs import RequestBudget
from mcs.core.checkpoint import read, write
from mcs.core.graph import Graph

from .admission import backup, probe
from .growth import audit


def review(g, state, report):
    state["failed_reviews"] = []
    for step in range(state["passes"]):
        plans = {}
        state["plans"].append(plans)
        for key in state["targets"]:
            try:
                plans.update(g.maintain(centers={key}, apply=True))
                if plans.get(key, {}).get("failed_reviews"):
                    state["failed_reviews"].append([step, key, "InvalidReview"])
            except (json.JSONDecodeError, KeyError) as exc:
                if isinstance(exc, KeyError) and exc.args != ("approved",):
                    raise
                state["failed_reviews"].append([step, key, type(exc).__name__])
            write(report, state)
        if not any(v["cuts"] for v in plans.values()):
            break


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("source", type=Path)
    p.add_argument("baseline", type=Path)
    p.add_argument("--model", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--cap", type=int, default=1000000)
    p.add_argument("--passes", type=int, default=4)
    a = p.parse_args()
    baseline = read(a.baseline)
    keys = {
        r["key"]
        for r in baseline["results"]
        if r["termination"] == "budget" or r.get("deliveries", 0) > 1
    }
    if not keys:
        p.error("No budget refusals or grouped views")
    a.folder.mkdir(parents=True, exist_ok=False)
    path = a.folder / "graph.db"
    backup(a.source, path)
    model = CappedModel(a)
    g = Graph(str(path), llm=model, budget=RequestBudget(strict=False))
    report = a.folder / "maintenance.json"
    try:
        pressure = {r["src"] for r in g.pressure()}
        state = dict(passes=a.passes, model=a.model, targets=sorted(keys), overlooked=0, plans=[])
        for r in baseline["results"]:
            if len(g.associate(r["key"]).encode()) != r["size"]:
                raise ValueError("Baseline does not match source")
            if r["size"] > g.view_bytes and r["key"] not in pressure:
                state["overlooked"] += 1
        state["before"] = audit(g)
        write(report, state)
        review(g, state, report)
        state["after"] = audit(g)
        write(report, state)
        if (
            state["before"]["records"] != state["after"]["records"]
            or state["after"]["unreachable_or_unproved"]
            or state["after"]["invalid_edges"]
        ):
            raise RuntimeError("Integrity failure")
    finally:
        g.shutdown()
    write(a.folder / "admission.json", probe(path, baseline["window"], keys))


if __name__ == "__main__":
    main()
