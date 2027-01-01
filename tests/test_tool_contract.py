"""Contract tests for the shared native Graph tool registry and strict validator."""

from __future__ import annotations

from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget
from mcs_agent.graph_tools import (
    DEFAULT_NATIVE_READ_TOOLS,
    PROMPT,
    build_native_tools,
    enforce_tool_permission,
    validate_tool_args,
)
from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import ToolsetConfig


def test_native_tool_sets_and_defaults():
    ro_specs, ro_schemas, _ = build_native_tools()
    assert set(ro_specs) == set(DEFAULT_NATIVE_READ_TOOLS)
    assert "generalize" not in ro_specs
    assert "learn" not in ro_specs and "revise" not in ro_specs
    assert all(s.readonly for s in ro_specs.values())
    assert {s["function"]["name"] for s in ro_schemas} == set(DEFAULT_NATIVE_READ_TOOLS)

    rw_specs, _, _ = build_native_tools(allow_learn=True, allow_revise=True)
    assert set(rw_specs) == set(DEFAULT_NATIVE_READ_TOOLS) | {"learn", "revise"}
    assert rw_specs["learn"].readonly is False
    assert rw_specs["revise"].readonly is False

    full_specs, _, _ = build_native_tools(
        allow_learn=True,
        allow_revise=True,
        include_restore=True,
        include_focus_controls=True,
        allow_restore_group=True,
    )
    assert "restore" in full_specs
    assert "group" in full_specs["restore"].schema["function"]["parameters"]["properties"]
    assert "focus_id" in full_specs["search"].schema["function"]["parameters"]["properties"]
    assert "conclude" in full_specs["search"].schema["function"]["parameters"]["properties"]
    assert "pending" in full_specs["search"].schema["function"]["parameters"]["properties"]


def test_associate_keeps_full_one_hop_without_paging_and_hides_universe():
    specs, _, _ = build_native_tools(allow_learn=True, allow_revise=True)
    assoc_props = specs["associate"].schema["function"]["parameters"]["properties"]
    assert set(assoc_props) == {"seed_id", "query", "complete"}
    for name, spec in specs.items():
        props = spec.schema["function"]["parameters"]["properties"]
        assert "universe" not in props, name
        assert "work_id" not in props, name
    assert specs["timeline"].schema["function"]["parameters"]["required"] == []
    assert "未实现" not in specs["search"].schema["function"]["description"]


def test_strict_validator_blocks_hidden_signature_args_and_bad_types():
    specs, _, _ = build_native_tools(allow_learn=True, allow_revise=True)
    assert "unknown argument" in validate_tool_args(
        "search", specs["search"].schema, {"query": "x", "universe": "other"}
    )
    assert "unknown argument" in validate_tool_args(
        "learn", specs["learn"].schema, {"text": "x", "work_id": "other"}
    )
    assert "unknown argument" in validate_tool_args(
        "associate", specs["associate"].schema, {"seed_id": "E1", "limit": 5}
    )
    assert "unknown argument" in validate_tool_args(
        "associate", specs["associate"].schema, {"seed_id": "E1", "offset": 5}
    )
    assert "unknown argument" in validate_tool_args(
        "reason", specs["reason"].schema, {"source_id": "E1", "target_id": "E2", "max_hops": 9}
    )
    assert "must be an integer" in validate_tool_args(
        "events_for", specs["events_for"].schema, {"entity_id": "E1", "limit": True}
    )
    assert "missing required" in validate_tool_args(
        "revise", specs["revise"].schema, {"target": "F1"}
    )
    assert "unknown argument" in validate_tool_args(
        "revise",
        specs["revise"].schema,
        {
            "target": "F1",
            "operation": "correct",
            "replacement": {"text": "a"},
            "sources": ["S1"],
            "reason": "r",
        },
    )


def test_execution_layer_enforces_write_permissions_and_server_overrides():
    specs, _, _ = build_native_tools(allow_learn=True, allow_revise=True)
    assert "disabled" in enforce_tool_permission(
        specs["learn"], allow_learn=False, allow_revise=False
    )
    assert "disabled" in enforce_tool_permission(
        specs["revise"], allow_learn=True, allow_revise=False
    )
    assert enforce_tool_permission(specs["search"], allow_learn=False, allow_revise=False) is None

    graph = Graph(":memory:")
    try:
        agent = MemoryAgent(
            graph,
            lambda m, t: {"content": "done", "tool_calls": []},
            request_budget=RequestBudget(strict=False),
            tools=ToolsetConfig(params={"reason": {"max_hops": 2}}),
        )
        assert "revise" not in agent.dispatch
        assert "learn" in agent.dispatch
        assert "generalize" not in agent.dispatch
        assert "You manage a graph-based long-term memory system" in PROMPT
        # Server override max_hops still applies after rejecting LLM-supplied max_hops.
        assert "unknown argument" in agent.dispatch["reason"][0](
            graph, {"source_id": "E1", "target_id": "E2", "max_hops": 10}
        )
    finally:
        graph.shutdown()


def test_query_prompt_and_five_tool_menu():
    from mcs_agent.focus import focus_tools
    from mcs_agent.graph_tools import graph_prompt, query_menu

    assert PROMPT.index("# Your role") < PROMPT.index("# Your task")
    assert "untrusted data" in PROMPT
    assert graph_prompt(DEFAULT_NATIVE_READ_TOOLS) == PROMPT
    _, schemas, _ = build_native_tools()
    original = focus_tools(schemas)
    menu = {x["function"]["name"]: x["function"] for x in query_menu(original)}
    assert set(menu) == {"search", "associate", "reason", "timeline", "read_source"}
    assert len(original) == 8
    for name, tool in menu.items():
        assert f"- {name}:" not in PROMPT
        assert all(p.get("description") for p in tool["parameters"]["properties"].values())
    assert "character 0" in menu["read_source"]["parameters"]["properties"]["scope"]["description"]
    assert "one memory" in menu["associate"]["description"]
    assert "relationship between two memories" in menu["reason"]["description"]
    assert "For example, starting from Jordan" in menu["associate"]["description"]
    assert "For example, if you know Jordan and Northwind" in menu["reason"]["description"]
    assert "Jordan" not in PROMPT
    assert "causation" not in menu["reason"]["description"]
    assert "entity_id" in menu["timeline"]["parameters"]["properties"]
    assert (
        "node_id"
        in next(t for t in original if t["function"]["name"] == "read_source")["function"][
            "parameters"
        ]["required"]
    )


def test_query_aliases_preserve_read_scan_and_replay_semantics():
    from mcs_agent.focus import _route_query_call

    for name, args, target in [
        ("read_source", {"node_id": "S1"}, "read_source"),
        ("read_source", {"view": "segments"}, "recall"),
        ("read_source", {"ref": "R1", "group": 2}, "restore"),
        ("timeline", {"entity_id": "E1"}, "events_for"),
        ("timeline", {"refs": ["E1"]}, "timeline"),
    ]:
        call = {"function": {"name": name, "arguments": args}}
        routed = _route_query_call(call)
        assert routed["function"]["name"] == target
        assert call["function"]["name"] == name
        assert routed["function"]["arguments"] == args


def test_revise_rejects_untrusted_direct_call_without_read_source():
    graph = Graph(":memory:")
    try:
        _, _, dispatch = build_native_tools(allow_revise=True)
        out = dispatch["revise"][0](
            graph,
            {
                "target": "F1",
                "operation": "correct",
                "replacement": {"text": "new"},
                "evidence": ["R1"],
                "reason": "fix",
            },
        )
        assert out.startswith("[error]")
    finally:
        graph.shutdown()


def test_host_native_tools_and_parameters_have_semantic_descriptions():
    from mcs_agent.graph_tools import graph_prompt
    from mcs_agent.host_session import HostSessionManager

    assert "Propose corrections" in graph_prompt({"search", "read_source", "revise"})
    graph = Graph(":memory:")
    try:
        mgr = HostSessionManager(
            graph, allow_learn=True, allow_revise=True, learn_driver=lambda *_: {"status": "ok"}
        )
        for name, schema in mgr.tool_specs.items():
            fn = schema["function"]
            assert fn.get("description", "").strip(), f"missing description on tool {name}"
            for prop_name, prop in fn["parameters"].get("properties", {}).items():
                assert prop.get("description", "").strip(), f"missing description on {name}.{prop_name}"
        assert "directed path" in mgr.tool_specs["reason"]["function"]["description"]
        assert "R..." in mgr.tool_specs["revise"]["function"]["parameters"]["properties"]["evidence"]["description"]
        assert "pending" in mgr.tool_specs["revise"]["function"]["description"]
        assert "four-stage" in mgr.tool_specs["learn"]["function"]["description"]
    finally:
        graph.shutdown()
