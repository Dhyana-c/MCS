"""MemoryAgent 的工具注册表与参数配置。

``BUILTIN_TOOLS`` 保留 8 个内置工具的历史定义（含 ``read_source``），供 ``ToolsetConfig``
按名称筛选与覆写参数；原生 ``Graph`` 运行时会经 ``configure_graph_tools()`` 接入
``events_for`` 与可选 ``revise``（由 ``auto_revise`` 控制）。工具 handler 只调用记忆门面的公共操作并返回文本；
计时、异常隔离和 ``ToolCallTrace`` 由 ``MemoryAgent._dispatch`` 统一处理。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mcs.stores.graph_store import REALITY as REALITY_UNIVERSE

__all__ = [
    "ToolSpec",
    "BUILTIN_TOOLS",
    "ToolsetConfig",
    "build_toolset",
    "MEMORY_TOOLS",
]


# === 内置工具 handler（纯：(memory, args) -> 文本；trace/异常隔离在 MemoryAgent._dispatch） ===


def _learn(memory: Any, args: dict) -> str:
    return memory.learn(args.get("text", ""))


def _search(memory: Any, args: dict) -> str:
    # Modes mirror ``Graph.search``; the schema exposes no universe (single-space product).
    return memory.search(args.get("query", ""), args.get("mode") or "hybrid")


def _associate(memory: Any, args: dict) -> str:
    # limit 从合并 args 取（支持 ToolsetConfig.params 覆盖），缺省 60。
    return memory.associate(
        args.get("seed_id", ""),
        limit=args.get("limit", 60),
    )


def _reason(memory: Any, args: dict) -> str:
    # max_hops 从合并 args 取（支持 ToolsetConfig.params 覆盖），缺省 6。
    return memory.find_path(
        args.get("source_id", ""),
        args.get("target_id", ""),
        max_hops=args.get("max_hops", 6),
    )


def _recall(memory: Any, args: dict) -> str:
    return memory.recall(args.get("limit", 5), args.get("universe") or REALITY_UNIVERSE)


def _timeline(memory: Any, args: dict) -> str:
    return memory.timeline(
        args.get("universe") or REALITY_UNIVERSE,
        args.get("limit", 0),
    )


def _generalize(memory: Any, args: dict) -> str:
    return memory.generalize(args.get("node_ids", []), args.get("focus"))


def _read_source(memory: Any, args: dict) -> str:
    return memory.read_source(args.get("node_id", ""))


@dataclass
class ToolSpec:
    """单个工具：对 LLM 暴露的 schema + 分发到记忆门面公共操作的纯 handler。

    Args:
        name: 工具名（LLM 经 tool calling 引用；也是 dispatch_table / ToolsetConfig
            的 key——故 ToolsetConfig.params 按工具名索引，非原语名）。
        schema: openai function tool schema（``{"type": "function", "function": {...}}``）。
        handler: ``(memory, args) -> str`` 纯函数；trace / 异常隔离由 ``MemoryAgent._dispatch`` 负责。
        readonly: 该工具是否只读（不改图）。``learn``=False（唯一写图工具）；其余 7 个默认 True。
    """

    name: str
    schema: dict
    handler: Callable[[Any, dict], str]
    readonly: bool = True


BUILTIN_TOOLS: dict[str, ToolSpec] = {
    "learn": ToolSpec(
        name="learn",
        schema={
            "type": "function",
            "function": {
                "name": "learn",
                "description": (
                    "Write text into the memory graph via the MCS ingest pipeline (extracts concepts automatically). "
                    "Call only when the user explicitly asks to remember it."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "Text to remember",
                        },
                    },
                    "required": ["text"],
                },
            },
        },
        handler=_learn,
        readonly=False,  # learn is the sole write tool—excluded from read-only recall
    ),
    "search": ToolSpec(
        name="search",
        schema={
            "type": "function",
            "function": {
                "name": "search",
                "description": (
                    "Search the memory graph for entry seed nodes (returns nodes with IDs). "
                    "mode=keyword matches text literally; mode=vector uses embeddings when available; "
                    "mode=hybrid combines both and falls back to keyword without a vector service."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Natural-language query",
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["keyword", "vector", "hybrid"],
                            "description": "Search mode (default hybrid)",
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        handler=_search,
    ),
    "associate": ToolSpec(
        name="associate",
        schema={
            "type": "function",
            "function": {
                "name": "associate",
                "description": (
                    "List one-hop neighbors (with IDs) of a seed node immediately. "
                    "Continue calling associate on neighbor IDs for multi-hop exploration."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "seed_id": {
                            "type": "string",
                            "description": "Seed node ID from search ([id:...])",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Max neighbors to return (default 60)",
                        },
                    },
                    "required": ["seed_id"],
                },
            },
        },
        handler=_associate,
    ),
    "reason": ToolSpec(
        name="reason",
        schema={
            "type": "function",
            "function": {
                "name": "reason",
                "description": (
                    "Find a connecting path between two known nodes (may return empty). "
                    "Pass IDs returned by prior tools."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "source_id": {
                            "type": "string",
                            "description": "Start node ID",
                        },
                        "target_id": {
                            "type": "string",
                            "description": "Target node ID",
                        },
                    },
                    "required": ["source_id", "target_id"],
                },
            },
        },
        handler=_reason,
    ),
    "recall": ToolSpec(
        name="recall",
        schema={
            "type": "function",
            "function": {
                "name": "recall",
                "description": (
                    "Recall recently recorded items (reverse order, bounded by limit and context budget)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "description": "Max items to return (default 5)",
                        },
                        "universe": {
                            "type": "string",
                            "description": "Target universe (default __reality__)",
                        },
                    },
                    "required": [],
                },
            },
        },
        handler=_recall,
    ),
    "timeline": ToolSpec(
        name="timeline",
        schema={
            "type": "function",
            "function": {
                "name": "timeline",
                "description": (
                    "Assemble a universe's event timeline in ascending chronological order (read-only). "
                    "Pass a work name for fictional universes or __reality__ for real-world events."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "universe": {
                            "type": "string",
                            "description": "Universe name or __reality__",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Max events to return (0 = unlimited, still bounded by budget)",
                        },
                    },
                    "required": ["universe"],
                },
            },
        },
        handler=_timeline,
    ),
    "generalize": ToolSpec(
        name="generalize",
        schema={
            "type": "function",
            "function": {
                "name": "generalize",
                "description": (
                    "Summarize the shared theme or higher-level concept across a set of nodes (read-only)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "node_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Node IDs to summarize",
                        },
                        "focus": {
                            "type": "string",
                            "description": "Optional context guiding generalization",
                        },
                    },
                    "required": ["node_ids"],
                },
            },
        },
        handler=_generalize,
    ),
    "read_source": ToolSpec(
        name="read_source",
        schema={
            "type": "function",
            "function": {
                "name": "read_source",
                "description": (
                    "Retrieve the original source chunk behind a fact/concept node (read-only) to verify exact quotes, numbers, or wording."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "node_id": {
                            "type": "string",
                            "description": "Fact/concept node ID to inspect",
                        },
                    },
                    "required": ["node_id"],
                },
            },
        },
        handler=_read_source,
    ),
}


@dataclass
class ToolsetConfig:
    """工具集配置：启用子集 + 按工具名覆盖参数。

    Attributes:
        enabled: 启用的工具名列表；None = 全部 12 个内置。含未知名时该名被忽略
            （不暴露 schema，LLM 调它 → ``[error] 未知工具``）。
        params: 按工具名（非原语名）覆盖参数；合并口径 ``handler(memory, {**llm_args, **params})``
            ——``params`` 覆盖 LLM 同名入参。如 ``{"reason": {"max_hops": 8}}``。
    """

    enabled: list[str] | None = None
    params: dict[str, dict] = field(default_factory=dict)


def build_toolset(
    registry: dict[str, ToolSpec],
    config: ToolsetConfig | None = None,
) -> tuple[list[dict], dict[str, tuple[Callable[[Any, dict], str], dict]]]:
    """按 ``ToolsetConfig`` 过滤注册表，产 ``(schemas_for_llm, dispatch_table)``。

    - ``enabled=None`` → 全部工具；否则仅含 enabled 列出的**已知**工具名（未知名跳过、
      不暴露 schema）。
    - ``dispatch_table[name] = (handler, params)``；``params = config.params.get(name, {})``，
      供 ``MemoryAgent._dispatch`` 合并 ``handler(memory, {**llm_args, **params})``（params 覆盖同名入参）。
    """
    cfg = config or ToolsetConfig()
    names = list(registry.keys()) if cfg.enabled is None else list(cfg.enabled)
    schemas: list[dict] = []
    dispatch: dict[str, tuple[Callable[[Any, dict], str], dict]] = {}
    for name in names:
        spec = registry.get(name)
        if spec is None:
            continue  # enabled 含未知工具名：跳过（schema 不暴露、dispatch 缺省→未知工具 error）
        schemas.append(spec.schema)
        dispatch[name] = (spec.handler, dict(cfg.params.get(name, {})))
    return schemas, dispatch


# 已废弃别名：= 全 12 内置 schemas（保外部 ``from ... import MEMORY_TOOLS`` 不断裂）。
# 逻辑已由 BUILTIN_TOOLS + build_toolset 取代；后续 change 移除。
MEMORY_TOOLS: list[dict] = [spec.schema for spec in BUILTIN_TOOLS.values()]
