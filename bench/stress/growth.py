"""Run independent growth waves through MCS. No labels enter the graph."""

import argparse
import hashlib
import random
from pathlib import Path

from bench.multihop_rag.full_eval import CappedModel
from bench.multihop_rag.graph_metrics import snapshot
from mcs import RequestBudget
from mcs.core.checkpoint import write
from mcs_agent import create_agent


def corpus(size, seed, linked=False):
    rng = random.Random(seed)
    codes = iter(rng.sample(range(100000, 1000000), size * 6))
    locations = iter(rng.sample(range(1000000, 10000000), size)) if linked else None
    for i in range(size):
        group = str(next(codes))
        items = [str(next(codes)) for _ in range(5)]
        if i % 2:
            text = f"Collection C{group} belongs to the Norvale Museum. "
            text += " ".join(
                f"Artifact P{x} belongs to the Norvale Museum. Artifact P{x} is part of collection C{group}."
                for x in items
            )
            text += f" On 2024-03-12 the museum photographed artifact P{items[0]}."
            question = f"Which collection contains artifact P{items[0]}?"
        else:
            text = f"研究部D{group}隶属于云岬科技。"
            text += "".join(
                f"员工A{x}受雇于云岬科技。员工A{x}在研究部D{group}工作。" for x in items
            )
            text += f"2025年5月8日，员工A{items[0]}参加了云岬科技的培训。"
            question = f"员工A{items[0]}在哪个研究部工作？"
        docs = [(f"doc-{i}", text)]
        target = group
        if linked:
            target = str(next(locations))
            if i % 2:
                extra = f"Collection C{group} is stored in vault V{target}."
                question = f"Which vault stores the collection containing artifact P{items[0]}?"
            else:
                extra = f"研究部D{group}的办公地点为园区B{target}。"
                question = f"员工A{items[0]}所属研究部在哪个园区办公？"
            docs.append((f"location-{i}", extra))
        yield docs, (question, target)


def digest(g, tables):
    h = hashlib.sha256()
    for t in tables:
        h.update(t.encode())
        for row in g.store.rows(f"SELECT * FROM {t} ORDER BY rowid"):
            h.update(repr(tuple(row)).encode())
    return h.hexdigest()


def audit(g):
    state = snapshot(g)
    state["records"] = digest(
        g, ["nodes", "documents", "fact_entities", "evidence", "events", "event_refs"]
    )
    state["routes"] = digest(g, ["adjacency", "cuts"])
    return state


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("--model", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--cap", type=int, default=3000000)
    p.add_argument("--seed", type=int, default=937)
    p.add_argument("--view", type=int, default=12000)
    p.add_argument("--waves", type=int, nargs="+", default=[6, 24, 60])
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--linked", action="store_true")
    p.add_argument("--passes", type=int, default=4)
    a = p.parse_args()
    if a.waves != sorted(set(a.waves)) or a.waves[0] < 2:
        p.error("Expected increasing cumulative group counts starting at 2 or more")
    if a.passes < 1 or not 1 <= a.workers <= 64:
        p.error("Expected positive passes and 1–64 workers")
    a.folder.mkdir(parents=True, exist_ok=False)
    write(a.folder / "config.json", dict(vars(a), folder=str(a.folder)))
    model = CappedModel(a)

    def open_agent():
        return create_agent(
            str(a.folder / "graph.db"),
            citation_memory=False,
            llm=model,
            budget=RequestBudget(strict=False),
            view_bytes=a.view,
            max_turns=8,
            allow_learn=False,
        )

    data = list(corpus(a.waves[-1], a.seed, a.linked))
    start = 0
    for end in a.waves:
        path = a.folder / f"wave-{end}.json"
        agent = open_agent()
        g = agent.memory
        report = {}
        try:
            report["ingest"] = g.ingest_documents(
                [doc for docs, _ in data[start:end] for doc in docs],
                checkpoint=a.folder,
                workers=a.workers,
                resolve_workers=min(a.workers, 4),
                progress=lambda s: write(a.folder / "progress.json", s),
            )
            for phase in ("before", "after"):
                if phase == "after":
                    report["maintenance"] = []
                    for _ in range(a.passes):
                        plans = g.maintain(max_centers=8, apply=True)
                        report["maintenance"].append(plans)
                        write(path, report)
                        if not any(v["cuts"] for v in plans.values()):
                            break
                state = report[phase] = audit(g)
                write(path, report)
                if phase == "after":
                    if (
                        state["records"] != report["before"]["records"]
                        or state["invalid_edges"]
                        or state["unreachable_or_unproved"]
                    ):
                        raise RuntimeError("Compression integrity check failed")
                    g.shutdown()
                    agent = open_agent()
                    g = agent.memory
                    report["restart_ok"] = audit(g) == state
                    if not report["restart_ok"]:
                        write(path, report)
                        raise RuntimeError("Restart changed the graph")
                answers = report[phase + "_answers"] = []
                for idx in sorted({0, 1, end - 2, end - 1}):
                    docs, (question, target) = data[idx]
                    required = [name for name, _ in docs]
                    traces = []
                    agent.on_trace = traces.append
                    reply = agent.chat(question)
                    tr = traces[-1]
                    answers.append(
                        dict(
                            docs=required,
                            question=question,
                            reply=reply,
                            target=target,
                            contains=target in reply,
                            retrieved=set(required).issubset(tr.ranked_docs),
                            cited=set(required).issubset(tr.ranked_used),
                            termination=tr.termination,
                        )
                    )
                    write(path, report)
                    if model.blocked:
                        raise RuntimeError("Budget or endpoint unavailable")
        finally:
            g.shutdown()
        start = end


if __name__ == "__main__":
    main()
