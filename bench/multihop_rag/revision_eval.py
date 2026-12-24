"""Inject one contradicted fact into a private copy of a completed native MultiHop-RAG run."""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from mcs import RequestBudget
from mcs.stores.graph_store import digest
from mcs_agent import create_agent

from .graph_eval import save

ORIGINAL = "Spotify erased thousands of AI-crafted songs from its platform"
CORRUPT = "Spotify did not erase any AI-crafted songs from its platform"


def inject(path, folder):
    folder.mkdir(parents=True, exist_ok=False)
    with (
        closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(folder / "graph.db")) as db,
    ):
        src.backup(db)
        keys = db.execute(
            "SELECT id FROM nodes WHERE kind='fact' AND content=?", (ORIGINAL,)
        ).fetchall()
        if len(keys) != 1:
            raise ValueError("Fixture needs exactly one matching Spotify fact")
        key = keys[0][0]
        refs = [
            r[0]
            for r in db.execute(
                "SELECT entity FROM fact_entities WHERE fact=? ORDER BY entity", (key,)
            )
        ]
        with db:
            db.execute(
                "UPDATE nodes SET content=?,signature=? WHERE id=?",
                (CORRUPT, digest(CORRUPT, refs), key),
            )
        return key


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("db", type=Path)
    p.add_argument("folder", type=Path)
    args = p.parse_args()
    key = inject(args.db, args.folder)
    traces = []
    agent = create_agent(
        str(args.folder / "graph.db"),
        citation_memory=False,
        model=os.environ["MCS_MODEL"],
        api_key=os.environ["MCS_API_KEY"],
        base_url=os.environ["MCS_BASE_URL"],
        provider="deepseek",
        thinking="disabled",
        auto_revise=True,
        trace_path=str(args.folder / "trace.db"),
        budget=RequestBudget(total=100000, strict=False),
        on_trace=traces.append,
    )
    g = agent.memory
    try:
        sources = g.evidence(key)
        reply = agent.chat(
            f"核实事实 {key}「{CORRUPT}」是否符合原文。发现明确抽取错误请提交修正，按原文回答并引用。"
        )
        after = g.store.node(key)["content"]
        history = g.revisions.history(key)
        applied = [r for r in history if r["status"] == "applied"]
        report = dict(
            run_id=traces[-1].run_id,
            target=key,
            reply=reply,
            termination=traces[-1].termination,
            before=CORRUPT,
            after=after,
            expected=ORIGINAL,
            exact=after == ORIGINAL,
            history=history,
            evidence_unchanged=sources == g.evidence(key),
            review_calls=g.writer.metrics,
        )
        if len(applied) == 1:
            g.revisions.undo(applied[0]["id"])
            report["rollback_ok"] = g.store.node(key)["content"] == CORRUPT
        save(args.folder, report)
    finally:
        g.shutdown()


if __name__ == "__main__":
    main()
