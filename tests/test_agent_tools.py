"""工具注册表测试：ToolSpec / BUILTIN_TOOLS / ToolsetConfig / build_toolset + _dispatch 包装层。

mock LLM（脚本化 callable）+ fake memory，不依赖真实 API / 真实 MCS。
"""

from __future__ import annotations

from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import BUILTIN_TOOLS, MEMORY_TOOLS, ToolSpec, ToolsetConfig, build_toolset


# === ToolSpec / BUILTIN_TOOLS / MEMORY_TOOLS 别名 ===


def test_builtin_tools_has_13():
    assert set(BUILTIN_TOOLS) == {
        "learn", "search", "associate", "reason", "recall", "timeline",
        "generalize", "arbitrate", "split", "merge",
        "get_cross_universe_edges", "link_cross_universe",
        "read_source",
    }
    for spec in BUILTIN_TOOLS.values():
        assert isinstance(spec, ToolSpec)
        assert spec.schema["type"] == "function"


def test_memory_tools_alias_is_13_schemas():
    """MEMORY_TOOLS 废弃别名 = 全 13 内置 schemas（保 import 不断裂）。"""
    assert len(MEMORY_TOOLS) == 13
    assert [s["function"]["name"] for s in MEMORY_TOOLS] == [
        "learn",
        "search",
        "associate",
        "reason",
        "recall",
        "timeline",
        "generalize",
        "arbitrate",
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
    from mcs_agent import memory as _memory
    from mcs_agent import tools as _tools

    expected = len(BUILTIN_TOOLS)  # 当前 13

    # tools.py 顶部模块 docstring：含「N 个内置工具」、且明细列了 read_source
    tools_doc = _tools.__doc__ or ""
    m = _re.search(r"(\d+) 个内置工具", tools_doc)
    assert m is not None, "tools.py 模块 docstring 缺「N 个内置工具」计数"
    assert int(m.group(1)) == expected, f"tools.py docstring 计数 {m.group(1)} != 实际 {expected}"
    assert "read_source" in tools_doc, "tools.py docstring 明细漏 read_source"

    # MemoryStore 类 docstring：含「N 个原语」、且明细列了 read_source
    store_doc = _memory.MemoryStore.__doc__ or ""
    m2 = _re.search(r"(\d+) 个原语", store_doc)
    assert m2 is not None, "MemoryStore docstring 缺「N 个原语」计数"
    assert int(m2.group(1)) == expected, f"memory.py docstring 计数 {m2.group(1)} != 实际 {expected}"
    assert "read_source" in store_doc, "MemoryStore docstring 明细漏 read_source"

    # MemoryAgent / loop.py：tools=None 注释与 enabled docstring 应含正确计数
    # （DEFAULT_SYSTEM_PROMPT 已含 read_source，这里只校计数不再写「12」）
    loop_blob = _loop.__doc__ or ""
    agent_doc = _loop.MemoryAgent.__doc__ or ""
    for label, text in (("loop 模块", loop_blob), ("MemoryAgent", agent_doc)):
        for stale in ("12 个工具", "12 个内置", "全 12 内置", "全部 12"):
            assert stale not in text, f"{label} docstring 仍含过期「{stale}」"



# === build_toolset ===


def test_build_toolset_default_all_13():
    schemas, dispatch = build_toolset(BUILTIN_TOOLS, None)
    names = {s["function"]["name"] for s in schemas}
    assert names == {
        "learn", "search", "associate", "reason", "recall", "timeline",
        "generalize", "arbitrate", "split", "merge",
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
        self.arbitrate_calls: list[tuple[list, str, int]] = []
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

    def arbitrate(self, node_ids: list, question: str, events_per_fact: int = 3) -> str:
        self.arbitrate_calls.append((list(node_ids), question, events_per_fact))
        return "adjudicated"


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


def test_dispatch_arbitrate_routes_to_memory():
    """arbitrate 工具 → memory.arbitrate（mock）。"""
    mem = _Memory()
    replies = iter(
        [_assistant(tool_calls=[_tc("1", "arbitrate", '{"node_ids":["f1","f2"],"question":"q"}')]),
         _assistant(content="done")]
    )
    agent = MemoryAgent(mem, lambda m, t: next(replies))
    agent.chat("x")
    assert mem.arbitrate_calls == [(["f1", "f2"], "q", 3)]  # 默认 events_per_fact=3


def test_dispatch_arbitrate_events_per_fact_override():
    """ToolsetConfig.params.arbitrate.events_per_fact 覆盖默认 3。"""
    mem = _Memory()
    replies = iter(
        [_assistant(tool_calls=[_tc("1", "arbitrate", '{"node_ids":["f1"],"question":"q"}')]),
         _assistant(content="done")]
    )
    agent = MemoryAgent(
        mem, lambda m, t: next(replies),
        tools=ToolsetConfig(params={"arbitrate": {"events_per_fact": 1}}),
    )
    agent.chat("x")
    assert mem.arbitrate_calls == [(["f1"], "q", 1)]  # params 覆盖为 1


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


# === migration-audit-fixes · A1：_learn handler work_id 透传 ===


def test_learn_handler_passes_work_id():
    """A1：_learn handler 把 args.work_id 透传给 memory.learn（触发 ③b 作品事件抽取）。"""
    from mcs_agent.tools import _learn

    mem = _Memory()
    _learn(mem, {"text": "作品文本", "work_id": "三国演义"})
    assert mem.learn_calls == [("作品文本", "三国演义")]
    # 无 work_id → None（走现实摄入）
    _learn(mem, {"text": "现实文本"})
    assert mem.learn_calls[-1] == ("现实文本", None)
