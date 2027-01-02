"""Run the ``mcs_agent`` HTTP server (default) or ``query`` / ``evaluate`` CLI.

- No arguments: launches the FastAPI chat server (``mcs_agent.app.run()``).
- ``query`` / ``evaluate``: runs the native ``MemoryAgent`` CLI against a Graph DB.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from mcs.core.config_env import resolve_settings
from mcs.core.index import configured_embedding
from mcs.core.request_budget import RequestBudget, request_scope
from mcs.stores.graph_store import storage_layout
from mcs_agent.builder import create_agent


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


def _run_cli(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="python -m mcs_agent", description=__doc__)
    p.add_argument("action", choices=["query", "evaluate"])
    p.add_argument("value")
    p.add_argument("--db")
    p.add_argument("--vectors", action="store_true")
    p.add_argument("--embedding", choices=("auto", "local", "http", "off"))
    p.add_argument("--auto-split", action="store_true")
    p.add_argument("--auto-revise", action="store_true")
    p.add_argument("--trace-db", help="Opt in to local recording of query, source and model text")
    p.add_argument("--model")
    p.add_argument("--provider")
    p.add_argument("--thinking", choices=("enabled", "disabled"))
    p.add_argument("--base-url")
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--working", type=int, default=50000)
    p.add_argument("--output", type=int, default=4096)
    p.add_argument("--total", type=int, default=262144)
    p.add_argument("--turns", type=int, default=12)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument(
        "--allow-estimate",
        action="store_true",
        help="Allow local UTF-8 byte estimation instead of a verified provider counter",
    )
    args = p.parse_args(argv)
    settings = resolve_settings(
        provider=args.provider,
        model=args.model,
        base_url=args.base_url,
        db_path=args.db,
        allow_estimate=True if args.allow_estimate else None,
    )
    args.db = settings.db_path
    args.provider = settings.provider
    args.model = settings.model
    args.base_url = settings.base_url
    args.allow_estimate = settings.allow_estimate
    if args.limit < 1 or args.turns < 1:
        p.error("Positive limit and turns required")
    if args.action == "query" and not Path(args.db).is_file():
        p.error("Database not found")
    if storage_layout(args.db) == "plugin":
        p.error("旧库请先运行 python -m mcs migrate --allow-estimate --source OLD --target NEW")
    if not args.allow_estimate:
        p.error(
            "Use Python RequestBudget(counter=...) for strict mode, or opt in with --allow-estimate"
        )
    if not args.model or not settings.has_credentials:
        p.error("Configure MCS_MODEL and MCS_API_KEY")
    encoder = configured_embedding(vectors=args.vectors, mode=args.embedding)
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
        api_key=settings.api_key,
        llm_auth_token=settings.auth_token,
        embedding=encoder,
        auto_split=args.auto_split,
        auto_revise=args.auto_revise,
        trace_path=args.trace_db,
        budget=budget,
        on_trace=traces.append,
        max_turns=args.turns,
    )
    try:
        with request_scope(budget) as ledger:
            if args.action == "query":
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
            else:
                evaluate(agent, Path(args.value), args.limit, traces)
            print(
                json.dumps(
                    {
                        "task_tokens": ledger.spent,
                        "write_calls": agent.memory.writer.metrics,
                    }
                )
            )
    finally:
        agent.memory.shutdown()


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return
    if args and args[0] not in ("query", "evaluate"):
        raise SystemExit(
            f"error: unrecognized arguments {' '.join(args)!r}. python -m mcs_agent takes no server "
            "options (use `mcs serve` for those) and only understands `query` / `evaluate`."
        )
    if args:
        _run_cli(args)
        return
    from mcs_agent.app import run

    run()


if __name__ == "__main__":
    main()
