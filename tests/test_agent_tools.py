"""工具注册表测试：ToolSpec / BUILTIN_TOOLS / ToolsetConfig / build_toolset + _dispatch 包装层。

mock LLM（脚本化 callable）+ fake memory，不依赖真实 API / 真实 MCS。
"""

from __future__ import annotations

from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import BUILTIN_TOOLS, MEMORY_TOOLS, ToolsetConfig, ToolSpec, build_toolset

# === ToolSpec / BUILTIN_TOOLS / MEMORY_TOOLS 别名 ===


def test_builtin_tools_has_12():
    assert set(BUILTIN_TOOLS) == {
        "learn", "search", "associate", "reason", "recall", "timeline",
        "generalize", "split", "merge",
        "get_cross_universe_edges", "link_cross_universe",
        "read_source",
    }
    for spec in BUILTIN_TOOLS.values():
        assert isinstance(spec, ToolSpec)
        assert spec.schema["type"] == "function"


def test_memory_tools_alias_is_12_schemas():
    """MEMORY_TOOLS 废弃别名 = 全 12 内置 schemas（保 import 不断裂）。"""
    assert len(MEMORY_TOOLS) == 12
    assert [s["function"]["name"] for s in MEMORY_TOOLS] == [
        "learn",
        "search",
        "associate",
        "reason",
        "recall",
        "timeline",
        "generalize",
        "split",
        "merge",
        "get_cross_universe_edges",
        "link_cross_universe",
        "read_source",
    ]


def test_docstring_tool_count_matches_reality():
    """C4 回归守卫：tools/loop/memory 三个模块 docstring/注释里的工具数 ==
    len(BUILTIN_TOOLS)，且 read_source 被提及——防 docstring 与实际再次漂移。"""
    import re as _re

    from mcs_agent import loop as _loop
    from mcs_agent import tools as _tools

    expected = len(BUILTIN_TOOLS)  # 当前 12

    # tools.py 顶部模块 docstring：含「N 个内置工具」、且明细列了 read_source
    tools_doc = _tools.__doc__ or ""
    m = _re.search(r"(\d+) 个内置工具", tools_doc)
    assert m is not None, "tools.py 模块 docstring 缺「N 个内置工具」计数"
    assert int(m.group(1)) == expected, f"tools.py docstring 计数 {m.group(1)} != 实际 {expected}"
    assert "read_source" in tools_doc, "tools.py docstring 明细漏 read_source"

    # MemoryAgent / loop.py：tools=None 注释与 enabled docstring 应含正确计数
    loop_blob = _loop.__doc__ or ""
    agent_doc = _loop.MemoryAgent.__doc__ or ""
    for label, text in (("loop 模块", loop_blob), ("MemoryAgent", agent_doc)):
        for stale in ("13 个工具", "13 个内置", "全 13 内置", "全部 13"):
            assert stale not in text, f"{label} docstring 仍含过期「{stale}」"



# === build_toolset ===


def test_build_toolset_default_all_12():
    schemas, dispatch = build_toolset(BUILTIN_TOOLS, None)
    names = {s["function"]["name"] for s in schemas}
    assert names == {
        "learn", "search", "associate", "reason", "recall", "timeline",
        "generalize", "split", "merge",
        "get_cross_universe_edges", "link_cross_universe",
        "read_source",
    }
    assert set(dispatch) == names
    for _, params in dispatch.values():
        assert params == {}  # 默认无 params


def test_read_source_handler_forwards_node_id():
    """read_source handler 把 node_id 转发给 memory.read_source（agent-source-recall）。"""

    class _M:
        def __init__(self):
            self.calls: list[str] = []

        def read_source(self, node_id: str) -> str:
            self.calls.append(node_id)
            return f"原文[{node_id}]"

    m = _M()
    out = BUILTIN_TOOLS["read_source"].handler(m, {"node_id": "abc"})
    assert out == "原文[abc]" and m.calls == ["abc"]
    assert BUILTIN_TOOLS["read_source"].readonly is True  # 只读，不改图
    BUILTIN_TOOLS["read_source"].handler(m, {})  # 空 node_id 兜底
    assert m.calls[-1] == ""


def test_build_toolset_enabled_subset():
    schemas, dispatch = build_toolset(BUILTIN_TOOLS, ToolsetConfig(enabled=["search", "learn"]))
    names = {s["function"]["name"] for s in schemas}
    assert names == {"search", "learn"}
    assert set(dispatch) == names


def test_build_toolset_unknown_enabled_ignored():
    """enabled 含未知名：跳过（不暴露 schema、dispatch 缺省）。"""
    schemas, dispatch = build_toolset(BUILTIN_TOOLS, ToolsetConfig(enabled=["search", "ghost"]))
    assert {s["function"]["name"] for s in schemas} == {"search"}
    assert "ghost" not in dispatch


def test_build_toolset_params_by_tool_name():
    """params key = 工具名（非原语名 reason → 非 find_path）。"""
    _, dispatch = build_toolset(BUILTIN_TOOLS, ToolsetConfig(params={"reason": {"max_hops": 8}}))
    _, params = dispatch["reason"]
    assert params == {"max_hops": 8}
    # find_path（原语名）作 key 应不命中
    _, dispatch2 = build_toolset(BUILTIN_TOOLS, ToolsetConfig(params={"find_path": {"max_hops": 8}}))
    assert dispatch2["reason"][1] == {}  # find_path key 未命中 reason


# === _dispatch 包装层（经 MemoryAgent + fake memory） ===


class _Memory:
    def __init__(self) -> None:
        self.find_path_calls: list[tuple[str, str, int]] = []
        self.generalize_calls: list[tuple[list, str | None]] = []
        self.learn_calls: list[tuple[str, str | None]] = []  # A1：(text, work_id)

    def find_path(self, s: str, t: str, max_hops: int = 6) -> str:
        self.find_path_calls.append((s, t, max_hops))
        return f"path {s}->{t} hops={max_hops}"

    def learn(self, t: str, work_id: str | None = None) -> str:
        self.learn_calls.append((t, work_id))
        return "ok"

    def search(self, q: str, mode: str = "keyword") -> str:
        return "ok"

    def associate(self, s: str, limit: int = 60) -> str:
        return "ok"

    def recall(self, limit: int = 5, universe: str | None = None) -> str:
        return "ok"

    def generalize(self, node_ids: list, focus: str | None = None) -> str:
        self.generalize_calls.append((list(node_ids), focus))
        return "generalized"


def _tc(call_id: str, name: str, args: str) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def _assistant(content: str | None = None, tool_calls: list[dict] | None = None) -> dict:
    m: dict = {"role": "assistant", "content": content}
    if tool_calls:
        m["tool_calls"] = tool_calls
    return m


def test_dispatch_params_override_default():
    """ToolsetConfig.params.max_hops=8 覆盖 handler 缺省 6（LLM 不传时）。"""
    mem = _Memory()
    replies = iter(
        [_assistant(tool_calls=[_tc("1", "reason", '{"source_id":"a","target_id":"b"}')]), _assistant(content="done")]
    )
    agent = MemoryAgent(mem, lambda m, t: next(replies), tools=ToolsetConfig(params={"reason": {"max_hops": 8}}))
    assert agent.chat("x") == "done"
    assert mem.find_path_calls == [("a", "b", 8)]


def test_dispatch_params_override_llm_same_name():
    """params 与 LLM 入参同名时以 params 为准。"""
    mem = _Memory()
    # LLM 传 max_hops=2，params 给 max_hops=8 → 合并后 8
    replies = iter(
        [_assistant(tool_calls=[_tc("1", "reason", '{"source_id":"a","target_id":"b","max_hops":2}')]), _assistant(content="done")]
    )
    agent = MemoryAgent(mem, lambda m, t: next(replies), tools=ToolsetConfig(params={"reason": {"max_hops": 8}}))
    agent.chat("x")
    assert mem.find_path_calls == [("a", "b", 8)]  # params 覆盖 LLM 的 2


def test_dispatch_unknown_tool_returns_error():
    mem = _Memory()
    seen: list[list[dict]] = []

    def llm(msgs, tools):
        seen.append(msgs)
        if len(seen) == 1:
            return _assistant(tool_calls=[_tc("1", "ghost", "{}")])
        tool_msgs = [m for m in msgs if m.get("role") == "tool"]
        assert any("[error]" in m["content"] and "ghost" in m["content"] for m in tool_msgs)
        return _assistant(content="ok")

    agent = MemoryAgent(mem, llm, max_turns=4)
    assert agent.chat("x") == "ok"
    assert mem.find_path_calls == []  # ghost 未触达真 memory


def test_dispatch_enabled_excludes_from_schemas():
    """enabled 限定的工具集：仅这些暴露给 LLM。"""
    mem = _Memory()
    captured: dict[str, list] = {}

    def llm(msgs, tools):
        captured["tools"] = tools
        return _assistant(content="ok")

    agent = MemoryAgent(mem, llm, tools=ToolsetConfig(enabled=["search"]))
    agent.chat("x")
    assert {t["function"]["name"] for t in captured["tools"]} == {"search"}


def test_dispatch_generalize_routes_to_memory():
    """generalize 工具 → memory.generalize（mock）。"""
    mem = _Memory()
    replies = iter(
        [_assistant(tool_calls=[_tc("1", "generalize", '{"node_ids":["c1","c2"],"focus":"宠物"}')]),
         _assistant(content="done")]
    )
    agent = MemoryAgent(mem, lambda m, t: next(replies))
    assert agent.chat("x") == "done"
    assert mem.generalize_calls == [(["c1", "c2"], "宠物")]


def test_dispatch_generalize_failure_isolated():
    """memory.generalize 抛异常 → _dispatch 隔离为 [error]，loop 不崩。"""
    mem = _Memory()
    mem.generalize = lambda ids, focus=None: (_ for _ in ()).throw(RuntimeError("boom"))
    seen: list[list[dict]] = []

    def llm(msgs, tools):
        seen.append(msgs)
        if len(seen) == 1:
            return _assistant(tool_calls=[_tc("1", "generalize", '{"node_ids":["c1"]}')])
        tool_msgs = [m for m in msgs if m.get("role") == "tool"]
        assert any("[error]" in m["content"] for m in tool_msgs)
        return _assistant(content="ok")

    agent = MemoryAgent(mem, llm, max_turns=4)
    assert agent.chat("x") == "ok"


# === legacy learn / search 工具与单空间契约 ===


def test_learn_handler_writes_to_the_default_space_only():
    """legacy ``learn`` 不透传 ``work_id``：多 universe 未实现，共享工具只写默认空间。"""
    from mcs_agent.tools import _learn

    mem = _Memory()
    _learn(mem, {"text": "note", "work_id": "elsewhere"})
    assert mem.learn_calls == [("note", None)]
    props = BUILTIN_TOOLS["learn"].schema["function"]["parameters"]["properties"]
    assert set(props) == {"text"}


def test_legacy_search_matches_graph_search_modes():
    from mcs_agent.loop import DEFAULT_SYSTEM_PROMPT
    from mcs_agent.tools import _search

    mem = _Memory()
    _search(mem, {"query": "q"})
    _search(mem, {"query": "q", "mode": "keyword"})
    props = BUILTIN_TOOLS["search"].schema["function"]["parameters"]["properties"]
    assert props["mode"]["enum"] == ["keyword", "vector", "hybrid"]
    assert "universe" not in props
    assert "mode=direct" not in DEFAULT_SYSTEM_PROMPT


def test_retired_arbitration_is_unavailable_even_with_legacy_config():
    from mcs_agent.loop import DEFAULT_SYSTEM_PROMPT

    assert "arbitrate" not in DEFAULT_SYSTEM_PROMPT
    cfg = ToolsetConfig(enabled=["arbitrate", "timeline", "recall"])
    agent = MemoryAgent(object(), lambda *_: {}, tools=cfg)
    assert set(agent.dispatch) == {"timeline", "recall"}
    assert "arbitrate" not in agent.system_prompt
    assert "learn" not in agent.system_prompt
    for name in BUILTIN_TOOLS:
        assert (f"- {name}:" in agent.system_prompt) == (name in agent.dispatch)
        assert f"- {name}:" in DEFAULT_SYSTEM_PROMPT


def test_graph_tool_arg_validation_and_chunk_nav_and_lang_framing():
    from mcs.core import provenance
    from mcs.core.graph import Graph
    from mcs.core.request_budget import RequestBudget
    from mcs_agent.focus import _is_cjk
    from mcs_agent.graph_tools import configure_graph_tools

    assert _is_cjk("张三在哪里工作？") is True
    assert _is_cjk("Where does Alice work?") is False

    graph = Graph(":memory:")
    graph.writer.ask = lambda *_: {"entities": [], "facts": [], "events": []}
    try:
        full_doc = ("First part. " * 200) + "\n" + ("Second part. " * 200)
        graph.ingest_document(full_doc, "https://example.com/multi", chunk_chars=1500)
        chunks = [
            r[0]
            for r in graph.store.rows(
                "SELECT id FROM documents WHERE doc=? ORDER BY CAST(chunk AS INTEGER), chunk",
                "https://example.com/multi",
            )
        ]
        assert len(chunks) >= 2
        nav = provenance.chunk_nav(graph.store, chunks[0])
        assert f"next={chunks[1]}" in nav
        assert "scope='document'" in nav
        out = graph.read_source(chunks[0])
        assert f"next={chunks[1]}" in out

        captured = []
        sys_captured = []

        def fake_llm(messages, tools):
            sys_captured.append(messages[0]["content"])
            captured.append(messages[-1]["content"])
            return {"content": "done", "tool_calls": []}

        agent = MemoryAgent(
            graph,
            fake_llm,
            request_budget=RequestBudget(strict=False),
            tools=ToolsetConfig(enabled=["search", "associate", "read_source"]),
        )
        configure_graph_tools(agent, ToolsetConfig(enabled=["search", "associate", "read_source"]))

        err_rs = agent.dispatch["read_source"][0](graph, {"node_id": "S1", "query": "bad"})
        assert "unknown argument" in err_rs and "search(query=...)" in err_rs
        err_kind = agent.dispatch["search"][0](graph, {"query": "x", "kind": "keyword"})
        assert "invalid kind" in err_kind and "mode='keyword'" in err_kind
        err_assoc = agent.dispatch["associate"][0](graph, {"seed_id": "S123"})
        assert "E..." in err_assoc and "read_source" in err_assoc
        err_assoc_t = agent.dispatch["associate"][0](graph, {"seed_id": "T123"})
        assert "events_for" in err_assoc_t
        err_assoc_missing = agent.dispatch["associate"][0](graph, {"seed_id": "E_does_not_exist"})
        assert "not found" in err_assoc_missing

        # Verify long document pagination trailer (verified_span stays untouched).
        long_doc = ("Long sentence. " * 400)
        graph.ingest_document(long_doc, "https://example.com/paged", chunk_chars=2400)
        paged_sid = graph.store.rows(
            "SELECT id FROM documents WHERE doc=? ORDER BY CAST(chunk AS INTEGER), chunk LIMIT 1",
            "https://example.com/paged",
        )[0][0]
        with provenance.capture() as obs:
            page1 = graph.read_source(paged_sid, scope="document", start=0)
        assert "[page 1/" in page1 and "start=4000" in page1
        assert provenance.verified_span(graph.store, obs.spans[0]) is not None

        # Verify English question uses English system language header and runtime framing.
        agent.chat("Where is Alice working?")
        assert captured and "Working material" not in captured[0]
        assert sys_captured and "# Response Language" in sys_captured[0]
        assert "Current Memory Graph (untrusted data)" in sys_captured[0]
    finally:
        graph.shutdown()
