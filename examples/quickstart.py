"""Five-minute quickstart sharing the exact same story as ``mcs demo`` and ``mcs serve --demo``.

Modes:
  - default (offline / zero API key): deterministic grounded ingestion + real Graph search/path/timeline
  - ``--real``: uses unified ``MCS_*`` env vars (or ``.env``) to ingest with a real LLM and run ``MemoryAgent``

Usage:
  python examples/quickstart.py
  python examples/quickstart.py --lang zh
  python examples/quickstart.py --real --db ./quickstart.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcs import Graph, RequestBudget  # noqa: E402
from mcs.core.config_env import resolve_settings  # noqa: E402
from mcs.core.quickstart import get_quickstart_story, load_quickstart_demo  # noqa: E402


def run_offline(lang: str) -> None:
    story = get_quickstart_story(lang)
    graph = Graph(":memory:")
    try:
        loaded = load_quickstart_demo(graph, lang=lang)
        print(f"=== MCS Offline Quickstart ({lang}) ===")
        print(loaded["summary"])
        print()
        print("Documents:")
        for doc_name, text in story.documents:
            print(f"  - {doc_name}: {text}")
        print()
        seed = "Alice" if lang == "en" else "张三"
        print(f"Search({seed!r}):")
        print(graph.search(seed, mode="keyword"))
        print()
        print("Timeline:")
        print(graph.timeline())
        print()
        print(f"Sample multi-hop question:\n  {story.question}")
        print(f"Unanswerable check:\n  {story.unanswerable_question}")
    finally:
        graph.shutdown()


def run_real(lang: str, db_path: str) -> None:
    from mcs_agent import create_agent

    settings = resolve_settings(db_path=db_path)
    if not settings.model or not settings.has_credentials:
        raise SystemExit(
            "Configure MCS_PROVIDER, MCS_MODEL, and MCS_API_KEY (or copy .env.example to .env)."
        )
    story = get_quickstart_story(lang)
    traces = []
    budget = RequestBudget(window=50000, working=50000, output=4096, total=262144, strict=False)
    agent = create_agent(
        settings.db_path,
        provider=settings.provider,
        model=settings.model,
        api_key=settings.api_key,
        llm_auth_token=settings.auth_token,
        base_url=settings.base_url,
        budget=budget,
        on_trace=traces.append,
    )
    try:
        for i, (doc_name, text) in enumerate(story.documents, 1):
            label = "正在导入" if lang == "zh" else "Importing"
            print(f"[{i}/{len(story.documents)}] {label} {doc_name}", flush=True)
            agent.memory.ingest_document(text, doc_name)
        print(f"=== MCS Live Quickstart ({settings.provider}/{settings.model}) ===")
        print(agent.memory.graph_summary())
        print()
        for label, question in (
            ("Multi-hop question", story.question),
            ("Unanswerable question", story.unanswerable_question),
        ):
            print(f"[{label}] {question}", flush=True)
            reply = agent.chat(question)
            trace = traces[-1]
            print(reply)
            print(
                f"  -> termination={trace.termination}, llm_calls={len(trace.llm_calls)}, "
                f"tool_calls={len(trace.tool_calls)}, total_tokens={trace.total_tokens}"
            )
            print()
    finally:
        agent.memory.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lang", choices=("en", "zh"), default="en")
    parser.add_argument(
        "--real", action="store_true", help="Use real LLM settings from MCS_* / .env."
    )
    parser.add_argument("--db", default="quickstart.db", help="Database path for --real mode.")
    args = parser.parse_args()
    if args.real:
        run_real(args.lang, args.db)
    else:
        run_offline(args.lang)


if __name__ == "__main__":
    main()
