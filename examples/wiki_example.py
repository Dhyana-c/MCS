"""演示原生 Graph 的文档分块、连续检索和有向路径查询。"""

from __future__ import annotations

import copy
import os
import sys
from pathlib import Path
from types import SimpleNamespace

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from mcs import MCS, Graph, MCSConfig, RequestBudget  # noqa: E402
from mcs.stores.graph_store import norm  # noqa: E402

WIKI_CHUNKS = [
    {
        "doc_id": "ai-wiki",
        "chunk_id": "ch1",
        "section_title": "1. 人工智能",
        "text": "人工智能是一门研究机器智能的学科。",
        "names": ["人工智能", "机器智能"],
    },
    {
        "doc_id": "ai-wiki",
        "chunk_id": "ch2",
        "section_title": "2. 机器学习",
        "text": "机器学习是人工智能的一个子领域。",
        "names": ["机器学习", "人工智能"],
    },
    {
        "doc_id": "ai-wiki",
        "chunk_id": "ch3",
        "section_title": "3. 深度学习",
        "text": "深度学习是机器学习的一个分支。",
        "names": ["深度学习", "机器学习"],
    },
]


def build_mock_mcs() -> MCS:
    mcs = MCS(Graph(":memory:"))
    responses = {
        chunk["text"]: {
            "entities": [
                {"id": f"e{i}", "name": name, "quote": name}
                for i, name in enumerate(chunk["names"])
            ],
            "facts": [{"text": chunk["text"], "refs": ["e0", "e1"], "quote": chunk["text"]}],
            "events": [],
        }
        for chunk in WIKI_CHUNKS
    }
    mcs.graph.writer.llm = SimpleNamespace(model="deterministic-example")
    mcs.graph.writer.ask = lambda _system, text: copy.deepcopy(responses[text])

    def resolve(data, universe, anchored=None):
        """Reuse exact names in this scripted fixture, never in production code."""
        matches = dict(anchored or {})
        for item in data["entities"]:
            if item["id"] in matches:
                continue
            rows = mcs.graph.store.rows(
                "SELECT entity FROM aliases WHERE universe=? AND name=? LIMIT 2",
                universe,
                norm(item["name"]),
            )
            if len(rows) == 1:
                matches[item["id"]] = rows[0][0]
        return matches, {}

    mcs.graph.writer.resolve = resolve
    return mcs


def build_real_mcs() -> MCS:
    from mcs.presets import Phase1Builder

    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        raise SystemExit("DEEPSEEK_API_KEY env var not set; cannot run real mode.")
    config = MCSConfig.knowledge_graph(write_llm="deepseek", read_llm="deepseek")
    config.plugin_configs["deepseek_llm"] = {
        "api_key": api_key,
        "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
    }
    config.plugin_configs["sqlite_storage"] = {"path": ":memory:"}
    return Phase1Builder(config, budget=RequestBudget(strict=False)).build()


def main() -> None:
    mode = os.environ.get("MCS_LLM_MODE", "mock").lower()
    print(f"== MCS wiki_example demo (mode={mode}) ==")
    mcs = build_real_mcs() if mode == "real" else build_mock_mcs()
    ids: dict[str, str] = {}
    try:
        print(f"\n-- Ingesting {len(WIKI_CHUNKS)} chunks --")
        for chunk in WIKI_CHUNKS:
            ctx = mcs.ingest(
                chunk["text"],
                doc_id=chunk["doc_id"],
                chunk_id=chunk["chunk_id"],
                section_title=chunk["section_title"],
            )
            result = ctx.native_result
            ids[chunk["names"][0]] = result.entity_ids["e0"]
            print(f"  {chunk['chunk_id']}: source={result.source_id} entities={result.entity_ids}")

        for turn, query in [("Turn 1", "机器学习"), ("Turn 2", "深度学习")]:
            print(f"\n-- {turn}: native search {query!r} --")
            print(mcs.search(query, mode="keyword"))

        if "机器学习" in ids and "深度学习" in ids:
            print("\n-- Directed relationship path --")
            print(mcs.find_path(ids["机器学习"], ids["深度学习"]))
    finally:
        mcs.shutdown()


if __name__ == "__main__":
    main()
