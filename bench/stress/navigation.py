"""Online tool-use check. Ask for an unseen fact ID using a unique text excerpt."""

import argparse
from pathlib import Path

from bench.multihop_rag.full_eval import CappedModel
from mcs import RequestBudget
from mcs.core.checkpoint import read, write
from mcs_agent import create_agent

from .admission import backup


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("source", type=Path)
    p.add_argument("baseline", type=Path)
    p.add_argument("--model", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--cap", type=int, default=700000)
    p.add_argument("--held-out", action="store_true")
    a = p.parse_args()
    a.folder.mkdir(parents=True, exist_ok=False)
    path = a.folder / "graph.db"
    backup(a.source, path)
    keys = [
        r["key"]
        for r in read(a.baseline)["results"]
        if r["termination"] == "budget" or r.get("deliveries", 0) > 1
    ]
    meter = CappedModel(a)
    traces = []
    agent = create_agent(
        str(path),
        citation_memory=False,
        llm=meter,
        budget=RequestBudget(strict=False),
        on_trace=traces.append,
        allow_learn=False,
        max_turns=10,
    )
    g = agent.memory
    results = []
    try:
        development = keys[::4] + ([keys[-1]] if keys and (len(keys) - 1) % 4 else [])
        sample = [k for k in keys if k not in development] if a.held_out else development
        for key in sample:
            rows = g.store.outgoing(key, -1)
            target = next(
                (
                    r
                    for r in reversed(rows[len(rows) * 3 // 4 :])
                    if r["kind"] == "fact"
                    and len(r["content"]) >= 45
                    and sum(r["content"][:45] in other["content"] for other in rows) == 1
                ),
                None,
            )
            if target is None:
                continue
            question = f"请从节点 {key} 出发，通过 associate 和 restore 查找可见关联中含以下原文片段的事实，返回该事实的完整节点 ID 和引用。片段为 {target['content'][:45]}"
            traces.clear()
            answer = agent.chat(question)
            trace = traces[-1]
            results.append(
                dict(
                    key=key,
                    question=question,
                    expected=target["id"],
                    reply=answer,
                    hit=target["id"] in answer,
                    termination=trace.termination,
                    tools=[t.tool_name for t in trace.tool_calls],
                    groups=[
                        e.detail
                        for e in trace.context_events
                        if e.kind in ("node_grouped", "restore_group")
                    ],
                )
            )
            write(a.folder / "results.json", results)
            if meter.blocked:
                raise RuntimeError("Budget or endpoint unavailable")
    finally:
        g.shutdown()


if __name__ == "__main__":
    main()
