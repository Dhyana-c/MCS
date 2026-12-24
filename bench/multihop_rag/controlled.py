"""Interleave two reads of a rebuilt graph with old and maintained snapshots."""

import argparse
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

from bench.stress.admission import backup
from mcs import Embedding, RequestBudget
from mcs.core.checkpoint import read, write
from mcs_agent import create_agent

from .full_eval import CachedMeter, CappedModel, MultiHopDataLoader, answer_question


def sample(queries, ids, seed, n):
    lookup = {q.query_id: q for q in queries}
    rng = random.Random(seed)
    groups = {}
    for key in ids:
        q = lookup[key]
        if q.question_type != "null_query":
            groups.setdefault(q.question_type, []).append(q)
    return [
        q
        for batch in zip(*(rng.sample(group, n) for group in groups.values()), strict=True)
        for q in batch
    ]


def main():
    p = argparse.ArgumentParser()
    for name in ("folder", "old", "rebuilt", "maintained"):
        p.add_argument(name, type=Path)
    p.add_argument("--model", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--seed", type=int, default=20261220)
    p.add_argument("--per-type", type=int, default=8)
    p.add_argument("--cap", type=int, default=15000000)
    p.add_argument("--resume", action="store_true")
    a = p.parse_args()
    a.window = 120000
    cfg = read(a.rebuilt / "config.json")
    old = read(a.old / "config.json")
    if any(cfg[k] != old[k] for k in ("corpus", "questions", "ids")):
        p.error("Mismatched baselines")
    _, queries = MultiHopDataLoader().load()
    qs = sample(queries, cfg["ids"], a.seed, a.per_type)
    for q in qs:
        if read(a.rebuilt / "answers" / (q.query_id + ".json"))["question"] != q.query:
            p.error("Changed question")
    a.folder.mkdir(parents=True, exist_ok=a.resume)
    config = dict(
        ids=[q.query_id for q in qs],
        model=a.model,
        window=a.window,
        seed=a.seed,
        sources=[str(f.resolve()) for f in (a.old, a.rebuilt, a.maintained)],
    )
    if a.resume and read(a.folder / "config.json") != config:
        p.error("Mismatched resume")
    write(a.folder / "config.json", config)
    model = CappedModel(a)
    meter = CachedMeter(Embedding(timeout=60))
    with ExitStack() as stack:
        agents = {}
        for name in ("old", "rebuilt", "maintained"):
            path = a.folder / (name + ".db")
            if not path.exists():
                backup(getattr(a, name) / "graph.db", path)
            agent = create_agent(
                str(path),
                citation_memory=False,
                llm=model,
                embedding=meter,
                budget=RequestBudget(window=a.window, output=8192, strict=False),
                max_turns=12,
                evidence_guidance=True,
                allow_learn=False,
            )
            g = agent.memory
            stack.callback(g.shutdown)
            if name == "maintained":
                g.index.refresh(100)
            if g.store.rows("SELECT 1 FROM vector_jobs LIMIT 1"):
                raise RuntimeError("Pending vectors")
            agents[name] = agent
        agents["repeat"] = agents["rebuilt"]
        rng = random.Random(a.seed)
        tasks = []
        for q in qs:
            for arm in rng.sample(list(agents), len(agents)):
                folder = a.folder / arm
                folder.mkdir(exist_ok=True)
                tasks.append((arm, q, folder / (q.query_id + ".json")))

        def one(task):
            arm, q, path = task
            if not path.exists():
                result = answer_question(agents[arm], q, [], model)
                write(path, result)
            return read(path)["termination"]

        terms = Counter()
        with ThreadPoolExecutor(a.workers) as pool:
            for term in pool.map(one, tasks):
                terms[term] += 1
                write(
                    a.folder / "progress.json",
                    dict(
                        completed=sum(terms.values()),
                        total=len(tasks),
                        terminations=terms,
                        vector_errors=meter.errors,
                    ),
                )


if __name__ == "__main__":
    main()
