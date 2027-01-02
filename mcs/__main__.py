"""Run an MCS smoke test, ingestion, maintenance, provenance inspection, or migration."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from mcs.core.audit import replay
from mcs.core.config_env import resolve_settings
from mcs.core.index import configured_embedding
from mcs.core.inspection import lineage, timeline
from mcs.core.llms import build_llm
from mcs.core.migrate import migrate
from mcs.core.quickstart import get_quickstart_story, load_quickstart_demo
from mcs.core.request_budget import RequestBudget, request_scope
from mcs.stores.graph_store import REALITY, storage_layout

from . import Graph


def demo(encoder, lang: str = "en"):
    graph = Graph(":memory:", embedding=encoder)
    try:
        story = get_quickstart_story(lang)
        loaded = load_quickstart_demo(graph, lang=lang)
        print(f"=== MCS Offline Demo ({lang}) ===")
        print(loaded["summary"])
        seed = "Alice" if lang == "en" else "张三"
        dept = "Platform Group" if lang == "en" else "智能平台组"
        print("\n[search]", seed)
        print(graph.search(seed, mode="keyword"))
        print("\n[timeline]")
        print(graph.timeline())
        target_hits = graph.store.rows("SELECT id FROM nodes WHERE kind='entity' AND name=?", dept)
        seed_hits = graph.store.rows("SELECT id FROM nodes WHERE kind='entity' AND name=?", seed)
        if seed_hits and target_hits:
            print(f"\n[path] {seed} -> {dept}")
            print(graph.find_path(seed_hits[0][0], target_hits[0][0]))
        print("\n[multi-hop question]", story.question)
        print("[unanswerable check]", story.unanswerable_question)
        if encoder:
            graph.index.refresh(100)
            if graph.store.rows("SELECT 1 FROM vector_jobs"):
                raise RuntimeError("Embedding smoke test failed")
            print(
                "\n[vector search]",
                graph.search("research department", mode="vector", kind="entity", limit=1),
            )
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
    p.add_argument("--db")
    p.add_argument(
        "--lang", choices=("en", "zh"), default="en", help="Language for demo sample data"
    )
    p.add_argument("--source", type=Path, help="Read-only legacy plugin database for migrate")
    p.add_argument("--target", type=Path, help="New native Graph database for migrate")
    p.add_argument("--vectors", action="store_true")
    p.add_argument("--embedding", choices=("auto", "local", "http", "off"))
    p.add_argument("--trace-db", help="Opt in to local recording of execution traces")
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
    p.add_argument("--model")
    p.add_argument("--provider")
    p.add_argument("--thinking", choices=("enabled", "disabled"))
    p.add_argument("--base-url")
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--working", type=int, default=50000)
    p.add_argument("--output", type=int, default=4096)
    p.add_argument("--total", type=int, default=262144)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--split-rounds", type=int, default=1)
    p.add_argument(
        "--allow-estimate",
        action="store_true",
        help="Allow local UTF-8 byte estimation instead of a verified provider counter",
    )
    args = p.parse_args()
    if args.action in ("query", "evaluate"):
        p.error(
            f"Agent CLI '{args.action}' has moved to `python -m mcs_agent {args.action}` "
            "to keep `mcs` free of `mcs_agent` dependencies."
        )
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
    encoder = configured_embedding(vectors=args.vectors, mode=args.embedding)
    if args.action == "reindex" and encoder is None:
        if args.embedding or os.getenv("MCS_EMBEDDING"):
            p.error("reindex requires an enabled embedding backend")
        encoder = configured_embedding(vectors=True)
    if args.limit < 1 or args.split_rounds < 1:
        p.error("Positive limit and split-rounds required")
    directory = bool(args.action == "ingest" and args.value and Path(args.value).is_dir())
    if args.repair_pending and args.action not in ("ingest", "supplement"):
        p.error("--repair-pending requires ingest or supplement")
    if args.html and args.action not in ("replay", "history"):
        p.error("--html requires replay or history")
    if args.split_rounds != 1 and args.action != "maintain":
        p.error("--split-rounds requires maintain")
    if args.checkpoint and not (args.action == "migrate" or directory or args.repair_pending):
        p.error("--checkpoint requires migrate, directory ingest, or --repair-pending")
    if args.action == "migrate":
        if not args.source or not args.target:
            p.error("migrate requires --source and --target")
        if not args.allow_estimate:
            p.error("Use Python RequestBudget(counter=...) or opt in with --allow-estimate")
        if not args.model or not settings.has_credentials:
            p.error("Configure MCS_MODEL and MCS_API_KEY for source-grounded rebuild")
        backend = build_llm(
            args.provider,
            args.model,
            api_key=settings.api_key,
            base_url=args.base_url,
            auth_token=settings.auth_token if args.provider == "claude" else None,
            thinking=args.thinking,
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
        if not args.trace_db or not Path(args.trace_db).is_file() or not args.value:
            p.error("Specify a trace database and run ID")
        if args.html:
            html = timeline(args.value, replay(args.trace_db, args.value))
            with args.html.open("x", encoding="utf-8") as out:
                out.write(html)
            return
        for entry in replay(args.trace_db, args.value):
            print(json.dumps(entry, ensure_ascii=False))
        return
    if args.action == "demo":
        demo(encoder, lang=args.lang)
        return
    if (
        args.action in ("ingest", "supplement", "history", "undo", "review", "source")
        and not args.value
        and not (args.action == "supplement" and args.repair_pending)
    ):
        p.error("Missing file or source ID")
    if args.action != "ingest" and not Path(args.db).is_file():
        p.error("Database not found")
    if directory and (not args.checkpoint or args.version):
        p.error("Directory ingest requires --checkpoint and does not support --version")
    if storage_layout(args.db) == "plugin" and args.repair_pending:
        p.error("Pending endpoint repair requires a graph database")
    if storage_layout(args.db) == "plugin" and args.action in (
        "ingest",
        "plan",
        "history",
        "undo",
        "review",
        "source",
        "reindex",
        "maintain",
        "supplement",
    ):
        p.error("旧库请先运行 python -m mcs migrate --allow-estimate --source OLD --target NEW")
    if args.action in ("plan", "reindex", "history", "undo", "source"):
        readonly = args.action in ("plan", "history", "source")
        graph = Graph(args.db, embedding=encoder, readonly=readonly)
        try:
            if args.action == "history":
                if args.html:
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
                # A missing model must not invalidate the existing index.
                encoder.encode(["MCS"])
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
    if not args.model or not settings.has_credentials:
        p.error("Configure MCS_MODEL and MCS_API_KEY")
    backend = build_llm(
        args.provider,
        args.model,
        api_key=settings.api_key,
        base_url=args.base_url,
        auth_token=settings.auth_token if args.provider == "claude" else None,
        thinking=args.thinking,
    )
    budget = RequestBudget(
        window=args.window, working=args.working, output=args.output, total=args.total, strict=False
    )
    graph = Graph(
        args.db,
        llm=backend,
        embedding=encoder,
        budget=budget,
        auto_split=args.auto_split,
        trace_path=args.trace_db,
    )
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
                                "SELECT id FROM documents WHERE universe=? AND doc IN (SELECT value FROM json_each(?))",
                                REALITY,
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
                        "write_calls": graph.writer.metrics,
                    }
                )
            )
    finally:
        graph.shutdown()


if __name__ == "__main__":
    main()
