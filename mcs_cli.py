"""Unified ``mcs`` console entry point kept outside ``mcs/`` to preserve package boundaries.

``mcs/`` never imports ``mcs_agent``. This thin top-level launcher routes:
- ``mcs serve``   -> ``mcs_agent.app.run`` (Web UI + HTTP API)
- ``mcs query`` / ``mcs evaluate`` -> ``mcs_agent.__main__.main``
- ``mcs doctor``  -> ``mcs.core.doctor.run_doctor``
- everything else -> ``mcs.__main__.main``
"""

from __future__ import annotations

import argparse
import json
import sys

from mcs.__main__ import main as mcs_main
from mcs.core.config_env import resolve_settings
from mcs.core.doctor import format_doctor_report, run_doctor
from mcs.core.graph import Graph
from mcs.core.index import configured_embedding
from mcs.core.models import main as models_main
from mcs.core.request_budget import RequestBudget
from mcs_agent.__main__ import main as agent_main
from mcs_mcp.installer import install_host


def _run_serve(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="mcs serve", description="Start the MCS Web UI and HTTP API."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", help="SQLite database path (overrides MCS_DB).")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Launch immediately with the built-in sample story (no API key required).",
    )
    parser.add_argument(
        "--allow-estimate", action="store_true", help="Opt in to UTF-8 byte budget estimation."
    )
    parser.add_argument(
        "--lang", choices=("en", "zh"), default="en", help="Language for --demo sample data."
    )
    parser.add_argument(
        "--vectors", action="store_true", help="Enable HTTP embedding vector search."
    )
    parser.add_argument(
        "--embedding",
        choices=("auto", "local", "http", "off"),
        help="Embedding backend mode (overrides MCS_EMBEDDING).",
    )
    args = parser.parse_args(argv)
    try:
        from mcs_agent.app import run
    except ImportError as exc:
        raise SystemExit(
            'Web UI dependencies missing. Install with: pip install "mcs-core[agent]"'
        ) from exc
    encoder = (
        configured_embedding(vectors=args.vectors, mode=args.embedding)
        if (args.vectors or args.embedding)
        else None
    )
    run(
        host=args.host,
        port=args.port,
        db_path=args.db,
        demo=args.demo,
        allow_estimate=args.allow_estimate,
        demo_lang=args.lang,
        embedding=encoder,
        embedding_mode=args.embedding,
    )


def _run_doctor(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="mcs doctor",
        description="Check Python, dependencies, config, database, and optional services.",
    )
    parser.add_argument("--db", help="Database path to inspect (overrides MCS_DB).")
    parser.add_argument(
        "--live", action="store_true", help="Send a minimal live LLM ping (may incur token cost)."
    )
    parser.add_argument("--json", action="store_true", help="Print JSON output.")
    args = parser.parse_args(argv)
    report = run_doctor(db_path=args.db, live=args.live)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_doctor_report(report))
    return 0 if report["ok"] else 1


def _run_revisions(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="mcs revisions",
        description="Inspect, approve, reject, or undo pending graph revision proposals without an API key.",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    def _add_db(p: argparse.ArgumentParser) -> None:
        p.add_argument("--db", help="Native SQLite graph database path (overrides MCS_DB).")

    p_list = sub.add_parser("list", help="List revision proposals.")
    _add_db(p_list)
    p_list.add_argument("--status", choices=("pending", "applied", "rejected", "undone"))
    p_list.add_argument("--limit", type=int, default=50)
    p_list.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="Show details and source context for a revision.")
    p_show.add_argument("id")
    _add_db(p_show)
    p_show.add_argument("--json", action="store_true")

    p_approve = sub.add_parser("approve", help="Approve and apply a pending revision proposal.")
    p_approve.add_argument("id")
    p_approve.add_argument("--reason", required=True, help="Human verification reason.")
    _add_db(p_approve)

    p_reject = sub.add_parser("reject", help="Reject a pending revision proposal.")
    p_reject.add_argument("id")
    p_reject.add_argument("--reason", required=True, help="Rejection reason.")
    _add_db(p_reject)

    p_undo = sub.add_parser("undo", help="Undo an applied revision proposal.")
    p_undo.add_argument("id")
    _add_db(p_undo)

    args = parser.parse_args(argv)
    db_path = args.db or resolve_settings(default_db="").db_path
    if not db_path:
        sys.stderr.write("error: no database path. Pass --db PATH or set MCS_DB.\n")
        return 2
    readonly = args.action in ("list", "show")
    try:
        graph = Graph(db_path, llm=None, readonly=readonly, budget=RequestBudget(strict=False))
    except Exception as exc:
        sys.stderr.write(f"error: failed to open database {db_path!r}: {exc}\n")
        return 1
    try:
        if args.action == "list":
            items = graph.revisions.list_revisions(status=args.status, limit=args.limit)
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
            elif not items:
                print("(none)")
            else:
                for item in items:
                    print(
                        f"{item['id']}  {item['status']:<8}  {item['operation']:<7}  "
                        f"{item['target']}  {item['proposal'].get('reason', '')}"
                    )
        elif args.action == "show":
            info = graph.revisions.show(args.id)
            print(json.dumps(info, ensure_ascii=False, indent=2))
        elif args.action == "approve":
            status = graph.revisions.decide(args.id, approved=True, reason=args.reason)
            print(f"{args.id}: {status}")
        elif args.action == "reject":
            status = graph.revisions.decide(args.id, approved=False, reason=args.reason)
            print(f"{args.id}: {status}")
        elif args.action == "undo":
            graph.revisions.undo(args.id)
            print(f"{args.id}: undone")
        return 0
    except Exception as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    finally:
        graph.shutdown()


def _run_install_host(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="mcs install-host",
        description="Install, preview, or uninstall MCS host-native MCP config and Skill.",
    )
    parser.add_argument("--host", choices=("claude", "codex", "both"), default="both")
    parser.add_argument("--project", help="Project root directory (default: current directory).")
    parser.add_argument(
        "--db",
        help="Override database path (default: ~/.mcs/projects/<hash>/memory.db outside Git).",
    )
    parser.add_argument("--allow-learn", action="store_true", help="Enable host-driven learn tool.")
    parser.add_argument(
        "--allow-revise", action="store_true", help="Enable pending revise proposal tool."
    )
    from mcs_mcp.server import HOST_TOOL_TIERS  # Local import keeps `mcs` CLI startup light.

    parser.add_argument(
        "--tools",
        choices=tuple(HOST_TOOL_TIERS),
        default="core",
        help="Host-native tool tier written into the MCP config (default core: search/read_source/restore).",
    )
    parser.add_argument(
        "--no-hooks",
        action="store_true",
        help="Skip the session hooks (session briefing and automatic note capture).",
    )
    parser.add_argument(
        "--no-capture",
        action="store_true",
        help="Install the hooks without storing the assistant's final text at each stop.",
    )
    parser.add_argument(
        "--recall",
        action="store_true",
        help="Also inject notes related to each prompt before the model answers.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing.")
    parser.add_argument("--uninstall", action="store_true", help="Remove matching MCS config/Skill.")
    args = parser.parse_args(argv)
    try:
        report = install_host(
            host=args.host,
            project_dir=args.project,
            db_path=args.db,
            allow_learn=args.allow_learn,
            allow_revise=args.allow_revise,
            tools=args.tools,
            hooks=not args.no_hooks,
            capture=not args.no_capture,
            recall=args.recall,
            dry_run=args.dry_run,
            uninstall=args.uninstall,
        )
    except Exception as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    prefix = "[dry-run] " if report["dry_run"] else ""
    print(f"{prefix}host={report['host']} db={report['db']}")
    print(f"{prefix}hooks={','.join(report['hooks']) or 'off'}")
    for act in report["actions"]:
        print(f"  - {act}")
    for warn in report["warnings"]:
        print(f"warning: {warn}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(
            "MCS — Maximum-Context Subgraph\n\n"
            "Common commands:\n"
            "  mcs demo [--lang en|zh]       Run the offline sample story (no API key)\n"
            "  mcs serve [--demo]            Start the Web UI at http://127.0.0.1:8000\n"
            "  mcs doctor [--live]           Verify environment, config, and database\n"
            "  mcs models list|pull bge-m3   Manage local embedding weights\n"
            "  mcs revisions <action>        Inspect, approve, reject, or undo proposals\n"
            "  mcs install-host              Configure Claude Code / Codex MCP, hooks and Skill\n"
            "  mcs ingest <path>             Ingest a file or directory into a Graph DB\n"
            '  mcs query "<question>"        Ask a question using the ReAct memory agent\n'
            "  mcs evaluate <jsonl>          Run small smoke evaluation JSONL\n"
            "  mcs plan|maintain|reindex     Inspect pressure, compact hubs, rebuild vectors\n"
            "  mcs supplement <source_id>    Retry/repair pending facts for a source\n"
            "  mcs history|undo|review|source|replay  Inspect lineage, undo, replay traces\n"
            "  mcs migrate --source --target Rebuild a legacy plugin DB read-only\n"
        )
        return 0
    cmd, rest = args[0], args[1:]
    if cmd == "models":
        return models_main(rest)
    if cmd == "serve":
        _run_serve(rest)
        return 0
    if cmd == "doctor":
        return _run_doctor(rest)
    if cmd == "revisions":
        return _run_revisions(rest)
    if cmd == "install-host":
        return _run_install_host(rest)
    if cmd in ("query", "evaluate"):
        agent_main(args)
        return 0

    old_argv = sys.argv
    sys.argv = ["mcs", *args]
    try:
        mcs_main()
    finally:
        sys.argv = old_argv
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
