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
    args = parser.parse_args(argv)
    try:
        from mcs_agent.app import run
    except ImportError as exc:
        raise SystemExit(
            'Web UI dependencies missing. Install with: pip install "mcs-core[agent]"'
        ) from exc
    run(
        host=args.host,
        port=args.port,
        db_path=args.db,
        demo=args.demo,
        allow_estimate=args.allow_estimate,
        demo_lang=args.lang,
    )


def _run_doctor(argv: list[str]) -> int:
    from mcs.core.doctor import format_doctor_report, run_doctor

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


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(
            "MCS — Maximum-Context Subgraph\n\n"
            "Common commands:\n"
            "  mcs demo [--lang en|zh]       Run the offline sample story (no API key)\n"
            "  mcs serve [--demo]            Start the Web UI at http://127.0.0.1:8000\n"
            "  mcs doctor [--live]           Verify environment, config, and database\n"
            "  mcs ingest <path>             Ingest a file or directory into a Graph DB\n"
            '  mcs query "<question>"        Ask a question using the ReAct memory agent\n'
            "  mcs migrate --source --target Rebuild a legacy plugin DB read-only\n"
        )
        return 0
    cmd, rest = args[0], args[1:]
    if cmd == "serve":
        _run_serve(rest)
        return 0
    if cmd == "doctor":
        return _run_doctor(rest)
    if cmd in ("query", "evaluate"):
        from mcs_agent.__main__ import main as agent_main

        agent_main(args)
        return 0
    from mcs.__main__ import main as mcs_main

    old_argv = sys.argv
    sys.argv = ["mcs", *args]
    try:
        mcs_main()
    finally:
        sys.argv = old_argv
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
