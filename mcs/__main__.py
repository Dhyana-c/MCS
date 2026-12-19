"""Run an MCS smoke test, ingestion, evaluation or query."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from mcs.core.request_budget import RequestBudget, request_scope
from mcs.stores.graph_store import storage_layout

from . import Embedding, Graph, create_agent


def demo(encoder):
    graph = Graph(":memory:", embedding=encoder)
    try:
        names = {"c": "公司甲", "d": "研发部", "a": "张三", "b": "李四", "x": "王五"}
        facts = [("d", "c", "研发部隶属于公司甲")]
        for role in ("a", "b", "x"):
            facts.extend(
                [
                    (role, "c", names[role] + "是公司甲员工"),
                    (role, "d", names[role] + "在研发部工作"),
                ]
            )
        event = "张三于2024年1月加入公司甲"
        body = "。".join([f[2] for f in facts] + [event])
        result = graph.ingest(
            body,
            data={
                "entities": [
                    {"name": name, "quote": name, "id": key} for key, name in names.items()
                ],
                "facts": [{"text": text, "quote": text, "refs": [a, b]} for a, b, text in facts],
                "events": [
                    {
                        "text": event,
                        "quote": event,
                        "refs": ["a", "c"],
                        "time": "2024年1月",
                        "date": "2024-01",
                    }
                ],
            },
        )
        c, a = result["entities"]["c"], result["entities"]["a"]
        plans = graph.propose(c)
        print("公司直接邻居（压缩前）", len(graph.store.outgoing(c)))
        graph.store.apply_cuts(plans)
        print("公司直接邻居（压缩后）", len(graph.store.outgoing(c)))
        print(graph.find_path(c, a))
        print(graph.find_path(a, c))
        print(graph.timeline(refs=[a]))
        if encoder:
            graph.index.refresh(100)
            if graph.store.rows("SELECT 1 FROM vector_jobs"):
                raise RuntimeError("Embedding smoke test failed")
            print(graph.search("research department", mode="vector", kind="entity", limit=1))
    finally:
        graph.shutdown()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=[
            "demo",
            "ingest",
            "query",
            "evaluate",
            "plan",
            "maintain",
            "reindex",
            "supplement",
            "history",
            "undo",
            "review",
            "source",
            "replay",
            "migrate",
        ],
    )
    p.add_argument("value", nargs="?")
    p.add_argument("--db", default="memory.db")
    p.add_argument("--source", type=Path, help="Read-only legacy plugin database for migrate")
    p.add_argument("--target", type=Path, help="New native Graph database for migrate")
    p.add_argument("--vectors", action="store_true")
    p.add_argument(
        "--auto-revise",
        action="store_true",
        help="Allow source-backed, independently reviewed edits",
    )
    p.add_argument("--trace-db", help="Opt in to local recording of query, source and model text")
    p.add_argument(
        "--repair-pending",
        action="store_true",
        help="Use the model to recover pending fact endpoints after ingest or instead of a general supplement",
    )
    p.add_argument("--checkpoint", type=Path, help="Private batch checkpoint directory")
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--resolve-workers", type=int, default=1)
    p.add_argument("--version")
    p.add_argument("--html", type=Path, help="Export replay or history to a new local HTML file")
    p.add_argument(
        "--auto-split", action="store_true", help="Review pressure after writes (extra model calls)"
    )
    p.add_argument("--model", default=os.getenv("MCS_MODEL"))
    p.add_argument("--provider", default="deepseek")
    p.add_argument("--thinking", choices=("enabled", "disabled"))
    p.add_argument("--base-url", default=os.getenv("MCS_BASE_URL"))
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--working", type=int, default=50000)
    p.add_argument("--output", type=int, default=4096)
    p.add_argument("--total", type=int, default=262144)
    p.add_argument("--turns", type=int, default=12)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--split-rounds", type=int, default=1)
    p.add_argument(
        "--allow-estimate",
        action="store_true",
        help="Allow local UTF-8 byte estimation instead of a verified provider counter",
    )
    args = p.parse_args()
    encoder = Embedding() if args.vectors or args.action == "reindex" else None
    if args.action == "migrate":
        from mcs_agent.builder import _PROVIDER_DEFAULT_BASE_URL
        from mcs_agent.llms import AGENT_LLM_REGISTRY, OpenAIAgentLLM

        from .core.migrate import migrate

        if not args.source or not args.target:
            p.error("migrate requires --source and --target")
        if args.provider not in AGENT_LLM_REGISTRY and args.provider != "openai":
            p.error(f"Unsupported provider: {args.provider}")
        key = os.getenv("MCS_API_KEY", "")
        if not args.model or (not key and args.provider != "ollama"):
            p.error("Configure MCS_MODEL and MCS_API_KEY for source-grounded rebuild")
        if args.thinking and args.provider == "claude":
            p.error("thinking requires an OpenAI-compatible provider")
        endpoint = args.base_url or _PROVIDER_DEFAULT_BASE_URL.get(args.provider)
        adapter = AGENT_LLM_REGISTRY.get(args.provider, OpenAIAgentLLM)
        backend = adapter(
            args.model,
            api_key=key or ("local" if args.provider == "ollama" else ""),
            base_url=endpoint,
            auth_token=os.getenv("MCS_AUTH_TOKEN") if args.provider == "claude" else None,
            **({"thinking": args.thinking} if args.thinking else {}),
        )
        budget = RequestBudget(
            window=args.window,
            working=args.working,
            output=args.output,
            total=args.total,
            strict=False,
        )
        report = migrate(
            args.source,
            args.target,
            llm=backend,
            embedding=encoder,
            budget=budget,
            checkpoint=args.checkpoint,
        )
        print(json.dumps(report, ensure_ascii=False))
        return
    if args.action == "replay":
        from .core.audit import replay

        if not args.trace_db or not Path(args.trace_db).is_file() or not args.value:
            p.error("Specify a trace database and run ID")
        if args.html:
            from .core.inspection import timeline

            html = timeline(args.value, replay(args.trace_db, args.value))
            with args.html.open("x", encoding="utf-8") as out:
                out.write(html)
            return
        for entry in replay(args.trace_db, args.value):
            print(json.dumps(entry, ensure_ascii=False))
        return
    if args.action == "demo":
        demo(encoder)
        return
    if args.limit < 1 or args.turns < 1 or args.split_rounds < 1:
        p.error("Positive limit and turns required")
    if (
        args.action
        in ("ingest", "query", "evaluate", "supplement", "history", "undo", "review", "source")
        and not args.value
        and not (args.action == "supplement" and args.repair_pending)
    ):
        p.error("Missing file, query or source ID")
    if args.action not in ("ingest", "evaluate") and not Path(args.db).is_file():
        p.error("Database not found")
    directory = args.action == "ingest" and Path(args.value).is_dir()
    if directory and (not args.checkpoint or args.version):
        p.error("Directory ingest requires --checkpoint and does not support --version")
    if args.repair_pending and args.action not in ("ingest", "supplement"):
        p.error("--repair-pending requires ingest or supplement")
    if storage_layout(args.db) == "plugin" and args.repair_pending:
        p.error("Pending endpoint repair requires a graph database")
    if storage_layout(args.db) == "plugin" and args.action in (
        "ingest",
        "query",
        "evaluate",
        "plan",
        "history",
        "undo",
        "review",
        "source",
        "reindex",
        "maintain",
        "supplement",
    ):
        p.error("旧库请先运行 python -m mcs migrate --source OLD --target NEW")
    if args.action in ("plan", "reindex", "history", "undo", "source"):
        graph = Graph(args.db, embedding=encoder)
        try:
            if args.action == "history":
                if args.html:
                    from .core.inspection import lineage

                    with args.html.open("x", encoding="utf-8") as out:
                        out.write(lineage(graph, args.value))
                else:
                    print(json.dumps(graph.revisions.history(args.value), ensure_ascii=False))
            elif args.action == "undo":
                graph.revisions.undo(args.value)
                print("undone", args.value)
            elif args.action == "source":
                print(graph.read_source(args.value, scope="context", limit=args.limit))
            elif args.action == "plan":
                print(json.dumps(graph.maintain(args.limit), ensure_ascii=False))
            else:
                graph.index.rebuild()
                count = graph.index.refresh(10**9)
                if graph.store.rows("SELECT 1 FROM vector_jobs"):
                    raise RuntimeError("Index incomplete. Check embedding service.")
                print("Indexed", count)
        finally:
            graph.shutdown()
        return
    if not args.allow_estimate:
        p.error(
            "Use Python RequestBudget(counter=...) for strict mode, or opt in with --allow-estimate"
        )
    key = os.getenv("MCS_API_KEY", "")
    if not args.model or (not key and args.provider != "ollama"):
        p.error("Configure MCS_MODEL and MCS_API_KEY")
    budget = RequestBudget(
        window=args.window, working=args.working, output=args.output, total=args.total, strict=False
    )
    traces = []
    agent = create_agent(
        args.db,
        model=args.model,
        provider=args.provider,
        thinking=args.thinking,
        base_url=args.base_url,
        api_key=key,
        embedding=encoder,
        auto_split=args.auto_split,
        auto_revise=args.auto_revise,
        trace_path=args.trace_db,
        budget=budget,
        on_trace=traces.append,
        max_turns=args.turns,
    )
    graph = agent.memory
    try:
        with request_scope(budget) as ledger:
            if args.action == "review":
                print(graph.revisions.review(args.value))
            elif args.action == "ingest":
                file = Path(args.value)
                if directory:
                    paths = sorted(
                        f
                        for f in file.iterdir()
                        if f.is_file() and f.suffix.lower() in {".txt", ".md"}
                    )
                    if not paths:
                        p.error("No .txt or .md files found")
                    print(
                        json.dumps(
                            graph.ingest_documents(
                                ((f.name, f.read_bytes().decode("utf-8")) for f in paths),
                                checkpoint=args.checkpoint,
                                workers=args.workers,
                                resolve_workers=args.resolve_workers,
                            )
                        )
                    )
                    if args.repair_pending:
                        sources = [
                            r[0]
                            for r in graph.store.rows(
                                "SELECT id FROM documents WHERE doc IN (SELECT value FROM json_each(?))",
                                json.dumps([f.name for f in paths]),
                            )
                        ]
                else:
                    chunks = graph.ingest_document(
                        file.read_bytes().decode("utf-8"), file.name, version=args.version
                    )
                    print(json.dumps(chunks))
                    if args.repair_pending:
                        sources = [c["source"] for c in chunks]
                if args.repair_pending:
                    print(
                        json.dumps(
                            graph.repair_pending(
                                sources, workers=args.workers, checkpoint=args.checkpoint
                            )
                        )
                    )
            elif args.action == "query":
                print(agent.chat(args.value))
                print(
                    json.dumps(
                        {
                            "termination": traces[-1].termination,
                            "run_id": traces[-1].run_id,
                            "revisions": traces[-1].revisions,
                            "tokens": traces[-1].total_tokens,
                            "rounds": token_breakdown(traces[-1]),
                            "evidence": traces[-1].evidence,
                        },
                        ensure_ascii=False,
                    )
                )
            elif args.action == "evaluate":
                evaluate(agent, Path(args.value), args.limit, traces)
            elif args.action == "maintain":
                print(json.dumps(graph.maintain(args.limit, apply=True, rounds=args.split_rounds)))
            elif args.repair_pending:
                print(
                    json.dumps(
                        graph.repair_pending(
                            args.value, workers=args.workers, checkpoint=args.checkpoint
                        )
                    )
                )
            else:
                print(json.dumps(graph.supplement(args.value)))
            print(
                json.dumps(
                    {
                        "task_tokens": ledger.spent,
                        "write_calls": graph.writer.metrics if isinstance(graph, Graph) else [],
                    }
                )
            )
    finally:
        graph.shutdown()


def token_breakdown(trace):
    return [
        {
            "input": c.token_usage.prompt_tokens,
            "output": c.token_usage.completion_tokens,
            "reasoning": c.token_usage.reasoning_tokens,
            "visible": c.token_usage.visible_tokens,
        }
        if c.token_usage
        else None
        for c in trace.llm_calls
    ]


def evaluate(agent, path, limit, traces):
    """Build a small JSONL corpus first, then score answers and cited evidence."""
    import time

    rows = []
    with path.open(encoding="utf-8-sig") as f:
        for line in f:
            if not line.strip():
                continue
            rows.append(json.loads(line))
            if len(rows) == limit:
                break
    for r in rows:
        agent.memory.ingest_document(r["text"], r["id"])
    for row in rows:
        if not row.get("question"):
            continue
        start = time.perf_counter()
        reply = agent.chat(row["question"])
        trace = traces[-1]
        print(
            json.dumps(
                {
                    "id": row["id"],
                    "reply": reply,
                    "answer_contains_all": all(t in reply for t in row["expect"])
                    if row.get("expect")
                    else None,
                    "evidence_contains_all": all(
                        t in "\n".join(trace.evidence.values()) for t in row["evidence"]
                    )
                    if row.get("evidence")
                    else None,
                    "seconds": round(time.perf_counter() - start, 3),
                    "calls": len(trace.llm_calls),
                    "tokens": trace.total_tokens,
                    "rounds": token_breakdown(trace),
                    "termination": trace.termination,
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
