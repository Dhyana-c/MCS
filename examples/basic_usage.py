"""MCS native Graph 最小端到端演示。

默认使用确定性的原生抽取结果，无网络、无 API 密钥；设置 ``MCS_LLM_MODE=real``
后通过保留的 ``Phase1Builder`` 门面调用真实 DeepSeek 或 Claude。
"""

from __future__ import annotations

import copy
import os
import sys
from pathlib import Path
from types import SimpleNamespace

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))


def _load_dotenv() -> None:
    env_path = _root / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()

from mcs import MCS, Graph, MCSConfig, RequestBudget  # noqa: E402
from mcs.stores.graph_store import norm  # noqa: E402

SAMPLE_TEXTS = [
    "深度学习是机器学习的一个子领域，使用多层神经网络。",
    "卷积神经网络是一种处理网格状数据的深度学习模型。",
    "循环神经网络擅长处理序列数据，如自然语言和时间序列。",
]
QUERY = "深度学习"


def _data(text: str, names: list[str], refs: list[str]) -> dict:
    return {
        "entities": [
            {"id": f"e{i}", "name": name, "quote": name} for i, name in enumerate(names)
        ],
        "facts": [{"text": text, "refs": refs, "quote": text}],
        "events": [],
    }


def build_mock_mcs() -> MCS:
    """Build the old facade over Graph and replace only the extraction request."""
    mcs = MCS(Graph(":memory:"))
    responses = {
        SAMPLE_TEXTS[0]: _data(SAMPLE_TEXTS[0], ["深度学习", "机器学习", "多层神经网络"], ["e0", "e1", "e2"]),
        SAMPLE_TEXTS[1]: _data(SAMPLE_TEXTS[1], ["卷积神经网络", "网格状数据", "深度学习"], ["e0", "e1", "e2"]),
        SAMPLE_TEXTS[2]: _data(SAMPLE_TEXTS[2], ["循环神经网络", "序列数据", "自然语言", "时间序列"], ["e0", "e1", "e2", "e3"]),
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

    provider = os.environ.get("MCS_LLM_PROVIDER", "deepseek").lower()
    if provider not in {"deepseek", "claude"}:
        raise SystemExit("MCS_LLM_PROVIDER must be deepseek or claude")
    config = MCSConfig.knowledge_graph(write_llm=provider, read_llm=provider)
    if provider == "claude":
        values = {
            "auth_token": os.environ.get("ANTHROPIC_AUTH_TOKEN", ""),
            "model": os.environ.get("ANTHROPIC_MODEL", "claude-3-5-sonnet-latest"),
            "base_url": os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        }
        if not values["auth_token"]:
            raise SystemExit("ANTHROPIC_AUTH_TOKEN env var not set")
    else:
        values = {
            "api_key": os.environ.get("DEEPSEEK_API_KEY", ""),
            "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
        }
        if not values["api_key"]:
            raise SystemExit("DEEPSEEK_API_KEY env var not set")
    config.plugin_configs[f"{provider}_llm"] = values
    config.plugin_configs["sqlite_storage"] = {"path": ":memory:"}
    return Phase1Builder(config, budget=RequestBudget(strict=False)).build()


def main() -> None:
    mode = os.environ.get("MCS_LLM_MODE", "mock").lower()
    print(f"== MCS basic_usage demo (mode={mode}) ==")
    mcs = build_real_mcs() if mode == "real" else build_mock_mcs()
    try:
        print(f"\n-- Ingesting {len(SAMPLE_TEXTS)} texts --")
        for text in SAMPLE_TEXTS:
            ctx = mcs.ingest(text)
            result = ctx.native_result
            print(
                f"  {text[:30]}… → entities={len(result.entity_ids)} "
                f"facts={len(result.fact_ids)} source={result.source_id}"
            )

        print(f"\n-- Native keyword search: {QUERY!r} --")
        print(mcs.search(QUERY, mode="keyword"))
    finally:
        mcs.shutdown()


if __name__ == "__main__":
    main()
