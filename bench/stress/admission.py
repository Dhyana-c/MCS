"""Offline transport probe on a SQLite backup, without answering any questions."""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from mcs import RequestBudget
from mcs.core.checkpoint import write
from mcs_agent import create_agent
from mcs_agent.llms import OpenAIAgentLLM


def backup(source, path):
    uri = source.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(path)) as dest:
        src.backup(dest)


def probe(path, window, selected=None):
    calls = []
    traces = []
    llm = OpenAIAgentLLM(model="offline", api_key="")

    received = []

    def capture(**payload):
        calls.append(payload)
        name, args = "associate", dict(seed_id=key)
        if len(calls) > 1:
            text = payload["messages"][-1]["content"]
            data, _ = json.JSONDecoder().raw_decode(text[text.index("{") :])
            node = data["node"]
            received.append(node)
            nav = node.get("navigation")
            if nav and nav["group"] < nav["groups"]:
                name, args = "restore", dict(ref=nav["ref"], group=nav["group"] + 1)
            else:
                name = None
        msg = (
            {"content": "done"}
            if not name
            else {
                "tool_calls": [
                    dict(
                        id="probe",
                        type="function",
                        function=dict(name=name, arguments=json.dumps(args)),
                    )
                ]
            }
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(model_dump=lambda: msg))], usage=None
        )

    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=capture)))
    budget = RequestBudget(window=window, working=window, strict=False)
    agent = create_agent(
        str(path), llm=llm, budget=budget, on_trace=traces.append, allow_learn=False,
        citation_memory=False,
    )
    g = agent.memory
    results = []
    try:
        keys = (
            selected
            if selected is not None
            else (k for (k,) in g.store.rows("SELECT id FROM nodes"))
        )
        sizes = sorted((len(g.associate(k).encode()), k) for k in keys)
        # Probe all over-target views plus the largest within target.
        normal = [pair for pair in sizes if pair[0] <= g.view_bytes]
        for size, key in sizes[0 if selected is not None else max(0, len(normal) - 1) :]:
            calls.clear()
            received.clear()
            traces.clear()
            view = g.associate(key)
            agent.chat("Inspect the neighborhood")
            parts = []
            for i, node in enumerate(received):
                text = node["text"]
                if i:
                    center, _, text = text.partition("\n")
                    if center != parts[0].partition("\n")[0]:
                        raise ValueError("Changed center")
                parts.append(text)
            actual = "\n".join(parts)
            lines = Counter(view.splitlines())
            delivered = Counter(actual.splitlines())
            full = lines == delivered
            results.append(
                dict(
                    key=key,
                    size=size,
                    full=full,
                    deliveries=len(received),
                    lines=lines.total(),
                    matched=(lines & delivered).total(),
                    calls=len(calls),
                    max_cost=max((budget.cost(c) for c in calls), default=0),
                    termination=traces[-1].termination,
                )
            )
        return dict(
            nodes=len(sizes), over_target=len(sizes) - len(normal), window=window, results=results
        )
    finally:
        g.shutdown()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("report", type=Path)
    p.add_argument("--window", type=int, default=50000)
    a = p.parse_args()
    if a.source.resolve() == a.report.resolve():
        p.error("Report must be a separate file")
    a.report.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=a.report.parent) as tmp:
        path = Path(tmp) / "snapshot.db"
        backup(a.source, path)
        write(a.report, probe(path, a.window))


if __name__ == "__main__":
    main()
