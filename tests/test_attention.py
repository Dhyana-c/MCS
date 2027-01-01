"""Bounded retrieval tests using deterministic tool responses."""

import json

from mcs import RequestBudget
from mcs_agent import create_agent
from mcs_agent.focus import QueryState, Record
from tests.graph_helpers import action, counter, provider


def run_script(responses, setup, question="核实例外", **limits):
    calls, traces = [], []
    budget = RequestBudget(counter=counter, **limits)

    def respond(payload):
        calls.append(payload)
        return responses[len(calls) - 1]

    agent = create_agent(":memory:", llm=provider(respond), budget=budget, on_trace=traces.append)
    try:
        setup(agent.memory)
        reply = agent.chat(question)
        assert reply == responses[-1]["content"]
        assert len(calls) == len(responses)
        assert all(counter(p) + budget.output + budget.margin <= budget.window for p in calls)
        return calls, traces[0]
    finally:
        agent.memory.shutdown()


def test_same_ids_across_queries_and_focus_do_not_reset_progress():
    def setup(graph):
        graph.search = lambda **kw: "[id:E1] 甲\n[id:E2] 乙"

    calls, trace = run_script(
        [action("search", query=q, focus_id=q) for q in ("甲乙", "甲", "乙")]
        + [{"content": "甲 [R1]"}],
        setup,
    )
    assert [e.detail for e in trace.context_events if e.kind == "duplicate_evidence"] == [
        "R2",
        "R3",
    ]
    assert [t["function"]["name"] for t in calls[-1]["tools"]] == ["read_source"]


def test_source_cache_and_cross_focus_review():
    reads = []

    def setup(graph):
        def read(node_id):
            reads.append(node_id)
            return f"[id:{node_id}] " + ("例外撤销。" if node_id == "SA" else "有效。")

        graph.read_source = read

    calls, trace = run_script(
        [
            action("read_source", node_id="SA", focus_id="A"),
            action("read_source", node_id="SB", focus_id="B"),
            action("read_source", node_id="SC", focus_id="C"),
            action("read_source", node_id="SA", focus_id="A"),
            {"content": "草稿"},
            {"content": "撤销 [R1] [R2] [R3]"},
        ],
        setup,
    )
    assert reads == ["SA", "SB", "SC"]
    assert any(e.kind == "cache_hit" and e.detail == "R1" for e in trace.context_events)
    assert {e.detail for e in trace.context_events if e.kind == "auto_restore"} == {
        "R1",
        "R2",
        "R3",
    }
    assert "tools" not in calls[-1]
    assert "例外撤销" in calls[-1]["messages"][-1]["content"]
    assert "草稿" not in str(calls[-1])
    assert trace.evidence["R1"].endswith("例外撤销。")


def test_declared_gaps_allow_one_more_lookup():
    def setup(graph):
        graph.search = lambda query: query

    calls, trace = run_script(
        [
            action("search", query="甲", focus_id="甲", pending=["甲", "乙"], done=True),
            {"content": "甲"},
            action("search", query="乙", focus_id="乙", done=True),
            {"content": "甲乙 [R1] [R2]"},
        ],
        setup,
    )
    assert "Pending items remain" in calls[2]["messages"][-1]["content"]
    assert sum(e.kind == "pending_check" for e in trace.context_events) == 1


def test_event_resampling_deduplicates_display_only():
    samples = iter(["[id:T1] 原文一\n第二行", "[id:T1] 原文一\n第二行\n[id:T2] 原文二"])

    def setup(graph):
        graph.events_for = lambda entity_id: next(samples)

    calls, trace = run_script(
        [
            action("events_for", entity_id="EA"),
            action("events_for", entity_id="EA"),
            {"content": "两条 [R2]"},
        ],
        setup,
    )
    prompt = calls[-1]["messages"][-1]["content"]
    assert prompt.count("原文一") == 1 and prompt.count("原文二") == 1
    assert "原文一\n第二行" in trace.evidence["R2"]


def test_staged_forgetting_retains_original_offset():
    state = QueryState()
    raw = "无关记录。" * 250 + "例外已撤销。" + "其他记录。" * 200
    rec = Record("A", "read_source {}", raw)
    state.records["R1"] = rec
    state.attention.observe("read_source", {}, "R1", rec, state.events)
    state.focus = "B"
    assert "例外已撤销" in state.project(1024)
    assert json.loads(state.project(512))["cross_focus_excerpts"]["A"] == ["R1", ""]
    assert "例外" not in state.project(256)
    assert state.restore({"ref": "R1", "offset": 1250}).split("\n", 1)[1] == raw[1250:]


def test_chunk_stage_and_restore_view_preserve_offset_and_text():
    raw = "[id:SA] 档案。" + "重复巡检内容完全一致。" * 140 + "例外已撤销。"

    def setup(graph):
        graph.search = lambda **kw: "[id:SA] 原文预览"
        graph.read_source = lambda node_id: raw

    calls, trace = run_script(
        [
            action("search", query="甲", kind="chunk"),
            action("read_source", node_id="SA"),
            action("restore", ref="R2"),
            action("restore", ref="R2", offset=len(raw) - 6),
            {"content": "已撤销 [R3] [R4]"},
        ],
        setup,
    )
    assert {t["function"]["name"] for t in calls[1]["tools"]} == {
        "search",
        "read_source",
    }
    assert (
        "ref"
        in next(t["function"] for t in calls[1]["tools"] if t["function"]["name"] == "read_source")[
            "parameters"
        ]["properties"]
    )
    assert len(calls[2]["tools"]) > 3
    assert "repeated 140x consecutively" in calls[3]["messages"][-1]["content"]
    assert trace.evidence["R3"].endswith(raw)
    assert trace.evidence["R4"].endswith(raw[-6:])


def test_partial_review_does_not_claim_full_evidence():
    state = QueryState()
    for i in range(3):
        ref = f"R{i + 1}"
        state.records[ref] = Record(str(i), "read_source {}", "文" * 4000)
        state.cache[str(i)] = ref
    state.prepare_review()
    state.project(1024)
    assert state.presented and all(state.presented.values())
    state.project(0)
    assert not state.presented


def test_long_loop_retrieves_first_evidence_with_bounded_requests():
    count = 1000
    high_water = 0
    turns = 0
    budget = RequestBudget(window=9000, output=256, margin=128, total=10_000_000, counter=counter)

    def respond(payload):
        nonlocal turns, high_water
        turns += 1
        high_water = max(high_water, counter(payload))
        if turns == count:
            return action("restore", ref="R1", focus_id="first")
        if turns > count:
            assert "首次例外" in payload["messages"][-1]["content"]
            return {"content": "首次例外 [R1]"}
        return action("search", query=str(turns), focus_id=f"f{turns}")

    agent = create_agent(":memory:", llm=provider(respond), budget=budget, max_turns=count)
    agent.memory.search = lambda query: ("首次例外" if query == "1" else query) + "正文" * 300
    try:
        assert agent.chat("查证") == "首次例外 [R1]"
        assert turns == count + 1 and high_water + 384 <= budget.window
    finally:
        agent.memory.shutdown()


def test_optional_review_cannot_overrun_task_budget():
    calls = iter(
        [
            action("read_source", node_id="SA"),
            action("read_source", node_id="SB"),
            {"content": "初步 [R1]"},
        ]
    )
    agent = create_agent(
        ":memory:",
        llm=provider(lambda _: next(calls)),
        budget=RequestBudget(window=2000, output=200, total=900, counter=lambda _: 100),
    )
    agent.memory.read_source = lambda node_id: f"[id:{node_id}] 记录"
    try:
        reply = agent.chat("比较")
        assert "复核完成前的初步回答" in reply and "初步 [R1]" in reply
    finally:
        agent.memory.shutdown()


def test_old_exception_outranks_routine_results_within_focus():
    state = QueryState()
    for i, result in enumerate(("例外已撤销。", "正常。", "最新结果。"), 1):
        ref = f"R{i}"
        rec = Record("main", "search", result)
        state.records[ref] = rec
        state.attention.observe("search", {}, ref, rec, state.events)
    state.recent = ["R3"]
    assert list(state.ranked_refs()) == ["R3", "R1", "R2"]
    state.keep["R2"] = None
    assert list(state.ranked_refs()) == ["R3", "R2", "R1"]


def test_complete_new_node_displaces_history_and_can_be_restored():
    from tests.graph_helpers import company

    calls = []
    traces = []

    def respond(payload):
        calls.append(payload)
        i = len(calls)
        if i == 1:
            return action("search", query="旧焦点")
        if i == 2:
            return action("associate", seed_id=center, focus_id="公司")
        if i == 3:
            return action("restore", ref="R2")
        return {"content": "完成 [R2]"}

    budget = RequestBudget(window=22000, working=9000, output=512, margin=256, counter=counter)
    agent = create_agent(
        ":memory:", llm=provider(respond), budget=budget, on_trace=traces.append, view_bytes=256
    )
    try:
        doc, data = company(120)
        center = agent.memory.ingest(doc, data=data)["entities"]["C"]
        expected = agent.memory.associate(center)
        assert len(expected) > 3000 and len(expected.splitlines()) == 122
        with agent.memory.query_scope("公司人员", "公司"):
            assert agent.memory.associate(center, limit=1) == expected
        agent.memory.search = lambda **kw: "旧焦点资料" * 800
        assert agent.chat("公司人员") == "完成 [R2]"
        for payload in calls[2:]:
            message = payload["messages"][-1]["content"]
            assert "旧焦点资料" not in message
            node = json.loads(message.split("(JSON data)\n")[1])["node"]
            assert node["text"] == expected and "next offset" not in expected
        assert sum(e.kind == "node_admitted" for e in traces[0].context_events) == 2
        assert any(e.kind == "reserve" for e in traces[0].context_events)
        assert all(counter(p) + 768 <= 22000 for p in calls)
    finally:
        agent.memory.shutdown()


def test_indivisible_node_larger_than_hard_window_never_sent():
    calls = []

    def respond(payload):
        calls.append(payload)
        return action("associate", seed_id="E1")

    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(window=10000, output=512, margin=256, counter=counter),
    )
    agent.memory.associate = lambda **kw: "整组" * 6000
    try:
        assert "split the node" in agent.chat("读取")
        assert len(calls) == 1
    finally:
        agent.memory.shutdown()


def test_conclusion_switch_resolves_only_cited_topics():
    state = QueryState()
    state.attention.pending.update({"甲": None, "乙": None})
    state.records["R1"] = Record("甲", "read_source {}", "甲仅在周三有效")
    state.update(
        {
            "focus_id": "乙",
            "conclude": {
                "topic": "甲",
                "answer": "甲有效",
                "exception": "仅周三",
                "evidence": ["R1"],
            },
        }
    )
    state.update({"conclude": {"topic": "乙", "answer": "乙有效", "evidence": ["R999"]}})
    state.records["R2"] = Record("乙", "search {}", "(none)")
    state.update({"conclude": {"topic": "乙", "answer": "乙空结论", "evidence": ["R2"]}})
    view = json.loads(state.project(2048))
    assert view["focus"] == "乙" and view["pending"] == ["乙"]
    assert view["conclusions"] == {
        "甲": {"answer": "甲有效", "exception": "仅周三", "evidence": ["R1"]}
    }
    assert not state.ready_to_review()


def test_multiple_nodes_cannot_replace_first_in_same_round():
    def setup(g):
        g.associate = lambda seed_id: seed_id + "完整邻域"

    first = action("associate", seed_id="EA")
    first["tool_calls"].extend(action("associate", seed_id="EB")["tool_calls"])
    calls, _ = run_script([first, action("associate", seed_id="EB"), {"content": "完成"}], setup)
    assert "EA完整邻域" in str(calls[1]) and "EB完整邻域" not in str(calls[1])
    assert "EB完整邻域" in str(calls[2])


def test_two_reads_of_one_source_do_not_close_other_topics():
    def setup(graph):
        graph.read_source = lambda **kw: "[id:S1] 第一份资料"
        graph.search = lambda **kw: "第二份资料"

    calls, trace = run_script(
        [
            action("read_source", node_id="S1"),
            action("read_source", node_id="S1", limit=3),
            action("read_source", node_id="S1", limit=4),
            action("search", query="乙"),
            {"content": "甲乙 [R1] [R4]"},
        ],
        setup,
    )
    assert "search" in [t["function"]["name"] for t in calls[3]["tools"]]
    assert not any(e.kind == "auto_restore" for e in trace.context_events)


def test_mixed_search_results_keep_graph_traversal_tools_visible():
    def setup(graph):
        graph.search = lambda **kw: "[id:EA] 实体A\n[id:SA] 原文预览"

    calls, _ = run_script(
        [
            action("search", query="A"),
            {"content": "完成 [R1]"},
        ],
        setup,
    )
    tool_names = {t["function"]["name"] for t in calls[1]["tools"]}
    assert {"associate", "reason", "timeline", "read_source", "search"} <= tool_names
