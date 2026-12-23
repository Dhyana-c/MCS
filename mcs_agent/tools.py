"""MemoryAgent 的工具注册表与参数配置。

``BUILTIN_TOOLS`` 保留 12 个内置工具的历史定义（含 ``read_source``），供 ``ToolsetConfig``
按名称筛选与覆写参数；原生 ``Graph`` 运行时会经 ``configure_graph_tools()`` 移除
``split`` / ``merge`` / 跨 universe 工具，并接入 ``events_for`` 与可选 ``revise``
（由 ``auto_revise`` 控制）。工具 handler 只调用记忆门面的公共操作并返回文本；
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
    return memory.learn(args.get("text", ""), args.get("work_id"))


def _search(memory: Any, args: dict) -> str:
    return memory.search(
        args.get("query", ""),
        args.get("mode", "keyword"),
        args.get("universe") or REALITY_UNIVERSE,  # None/空串（LLM 传 null/""）归一现实
    )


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


def _split(memory: Any, args: dict) -> str:
    return memory.split_concept(args.get("node_id", ""), args.get("focus"))


def _merge(memory: Any, args: dict) -> str:
    return memory.merge_concepts(args.get("node_ids", []), args.get("focus"))


def _get_cross_universe_edges(memory: Any, args: dict) -> str:
    return memory.get_cross_universe_edges(args.get("node_id", ""), args.get("limit", 50))


def _link_cross_universe(memory: Any, args: dict) -> str:
    return memory.link_cross_universe(args.get("source_id", ""), args.get("target_id", ""))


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
        readonly: 该工具是否只读（不改图）。``learn``=False（唯一写图工具）；其余 6 个默认
            True。只读召回（``/recall``）经 ``READONLY_TOOL_NAMES`` 按 ``readonly`` 取白名单——
            **新增写图工具 MUST 标 ``readonly=False``**，否则会被静默放进只读召回、破坏
            "召回 MUST NOT 写图"（白名单而非 ``if name != "learn"`` 黑名单，避免漏维护）。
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
                        "work_id": {
                            "type": "string",
                            "description": (
                                "Optional work universe tag: when non-empty, ingests under that work universe "
                                "and triggers narrative event extraction; omit for __reality__."
                            ),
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
                    "mode=keyword does literal/keyword matching; mode=direct returns top hubs; "
                    "use mode=vector only when backed by a vector-capable Graph."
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
                            "enum": ["keyword", "direct", "vector"],
                            "description": "Search mode (default keyword)",
                        },
                        "universe": {
                            "type": "string",
                            "description": "Target universe (default __reality__)",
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
    "split": ToolSpec(
        name="split",
        schema={
            "type": "function",
            "function": {
                "name": "split",
                "description": (
                    "Split a coupled node (mixed category/specialization or merged distinct entities) into separate nodes (write). "
                    "Do not split coherent or merely poorly worded nodes; re-search before reusing returned IDs."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "node_id": {"type": "string", "description": "Node ID to split"},
                        "focus": {"type": "string", "description": "Optional split intent/context"},
                    },
                    "required": ["node_id"],
                },
            },
        },
        handler=_split,
        readonly=False,
    ),
    "merge": ToolSpec(
        name="merge",
        schema={
            "type": "function",
            "function": {
                "name": "merge",
                "description": (
                    "Merge duplicate/synonymous nodes representing the exact same entity (write, >=2 IDs). "
                    "Never merge homonyms or mutually exclusive nodes; re-search before reusing returned IDs."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "node_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Node IDs to merge (>=2)",
                        },
                        "focus": {"type": "string", "description": "Optional merge context"},
                    },
                    "required": ["node_ids"],
                },
            },
        },
        handler=_merge,
        readonly=False,
    ),
    "get_cross_universe_edges": ToolSpec(
        name="get_cross_universe_edges",
        schema={
            "type": "function",
            "function": {
                "name": "get_cross_universe_edges",
                "description": (
                    "List cross-universe bridges for a node (read-only). Single-universe queries do not cross universes by default."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "node_id": {
                            "type": "string",
                            "description": "Node ID to inspect",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Max edges to return (default 50)",
                        },
                    },
                    "required": ["node_id"],
                },
            },
        },
        handler=_get_cross_universe_edges,
    ),
    "link_cross_universe": ToolSpec(
        name="link_cross_universe",
        schema={
            "type": "function",
            "function": {
                "name": "link_cross_universe",
                "description": (
                    "Create a cross-universe bridge between two nodes from DIFFERENT universes representing the same entity (write). "
                    "Never use for same-universe pairs."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "source_id": {"type": "string", "description": "First node ID"},
                        "target_id": {"type": "string", "description": "Second node ID"},
                    },
                    "required": ["source_id", "target_id"],
                },
            },
        },
        handler=_link_cross_universe,
        readonly=False,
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


# 只读工具白名单：由 ``ToolSpec.readonly`` 元数据驱动（非 ``if name != "learn"`` 黑名单）。
# 新增写图工具标 ``readonly=False`` 即自动排除出只读召回——避免黑名单漏维护、静默破坏
# "召回 MUST NOT 写图"（本仓由 ``ToolSpec.readonly`` 元数据落地；``memory-management-ui`` spec 已随 ``mcs_mem`` 迁出）。
READONLY_TOOL_NAMES: tuple[str, ...] = tuple(
    name for name, spec in BUILTIN_TOOLS.items() if spec.readonly
)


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
