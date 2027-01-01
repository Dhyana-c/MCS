"""Read coverage, tool turn telemetry and grounded review excerpts."""

import json

import pytest

from mcs import RequestBudget
from mcs.core.adapters import SourceUnit
from mcs_agent import create_agent
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState
from tests.graph_helpers import action, provider


def test_trace_distinguishes_parallel_from_later_repeats():
    traces = []
    answers = iter([])
    agent = create_agent(
        ":memory:",
        llm=provider(lambda _: next(answers)),
        budget=RequestBudget(strict=False),
        on_trace=traces.append,
    )
    try:
        source = agent.memory.ingest(
            "Check the sealed crate.", data=dict(entities=[], facts=[], events=[])
        )["source"]
        call = action("read_source", node_id=source)
        answers = iter(
            [
                {"tool_calls": call["tool_calls"] * 2},
                call,
                {"content": "The crate is sealed."},
            ]
        )
        agent.chat("What about the crate?")
        reads = list(traces[0].observations.values())
        assert [r["turn"] for r in reads] == [1, 1, 2]
        assert [r["duplicate_read"] for r in reads] == [False, True, True]
    finally:
        agent.memory.shutdown()


@pytest.fixture
def agent():
    llm = provider(lambda _: {"content": '{"entities":[],"facts":[],"events":[]}'})
    client = create_agent(":memory:", llm=llm, budget=RequestBudget(strict=False))
    try:
        yield client
    finally:
        client.memory.shutdown()


def read_source(state, agent, sid, **args):
    call = action("read_source", node_id=sid, **args)["tool_calls"][0]
    state.execute(agent, call, [])
    return state.recent[-1]


def test_read_map_shows_real_offsets_not_search_previews_or_cache_copies(agent):
    body = "Friday delivery confirmed. " * 220
    sid = agent.memory.ingest_document(body, "orders")[0]["source"]
    state = QueryState(read_guidance=True)
    state.execute(agent, action("search", query="Friday")["tool_calls"][0], [])
    assert "already_read" not in json.loads(state.project(8000))
    ref = read_source(state, agent, sid, scope="document")
    state.recent.clear()
    repeat = read_source(state, agent, sid, scope="document")
    view = json.loads(state.project(8000))
    short = state.codec.shorten(sid)
    assert view["already_read"] == [f"{ref} {short} document[0:4000]"]
    assert "read_source(ref=" in view["read_hint"]
    assert state.restore({"ref": repeat}).endswith(state.records[ref].text[:3000])
    state.recent.clear()
    page = read_source(state, agent, sid, scope="document", start=4000)
    assert not state.records[page].duplicate_read
    view = json.loads(state.project(8000))
    assert f"{page} {short} document[4000:{len(body)}]" in view["already_read"]
    assert "read_hint" not in view
    state._retire_read(ref)
    assert ref not in str(json.loads(state.project(8000))["already_read"])
    state.prepare_review(final=True)
    assert "already_read" not in json.loads(state.project(8000))


def test_same_coordinates_in_two_versions_do_not_hide_a_correction(agent):
    state = QueryState()
    for version, value in [("1", "East"), ("2", "West")]:
        sid = agent.memory.ingest_document(value, "gate", version=version)[0]["source"]
        ref = read_source(state, agent, sid, scope="document")
        assert value in state.records[ref].preview()
        assert not state.records[ref].duplicate_read


@pytest.mark.parametrize("scope", ["document", "chunk"])
def test_excerpt_is_from_one_catalog_unit_and_carries_its_own_context(agent, scope):
    before = "Dispatch review. " + "".join(f"Item {i} checked. " for i in range(46))
    update = (
        "Warehouse:\n"
        + "".join(f"Do not use bay {i}. " for i in range(10))
        + "Lime shipment cancelled."
    )
    other = "The unrelated export has gone ahead."
    body = before + update + other

    class Transcript:
        def segment(self, text):
            assert text == body
            a, b = len(before), len(before + update)
            return [
                SourceUnit(0, a, role="planner", seq_id=0),
                SourceUnit(a, b, role="dispatcher", seq_id=7, anchor_time="2025-07-08"),
                SourceUnit(b, len(body), role="manager", seq_id=8),
            ]

    sid = agent.memory.ingest_document(body, "transcript")[0]["source"]
    agent.memory.build_catalog(adapter=Transcript())
    state = QueryState(attention=Attention("Lime shipment"), read_guidance=True)
    ref = read_source(state, agent, sid, scope=scope)
    state.prepare_review(final=True)
    item = json.loads(state.project(550))["observations"][0]
    assert "Lime shipment cancelled." in item["relevant_excerpt"]
    assert other not in item["relevant_excerpt"]
    assert item["excerpt_context"] == {"speaker": "dispatcher", "turn": 7, "time": "2025-07-08"}
    assert item["relevant_excerpt"].strip("…") in update
    assert "dispatcher" not in state.records[ref].text
    assert state.visible[ref] == item["next_offset"]


def test_source_text_cannot_forge_catalog_speaker(agent):
    body = "".join(f"Status {i}. " for i in range(150)) + "Manager: shipment cancelled."
    sid = agent.memory.ingest_document(body, "plain")[0]["source"]
    state = QueryState(attention=Attention("shipment"), read_guidance=True)
    read_source(state, agent, sid, scope="document")
    state.prepare_review(final=True)
    item = json.loads(state.project(500))["observations"][0]
    assert "excerpt_context" not in item
    assert "shipment" in item["relevant_excerpt"]


def test_related_exception_beats_one_extra_term_but_not_zero_overlap():
    from mcs_agent.attention import source_excerpt

    text = (
        "North gate freight authorized. "
        + "Routine deliveries are welcome. " * 12
        + "North gate cancelled."
    )
    quote, _ = source_excerpt(text, {"north", "gate", "freight"}, 70)
    assert "North gate cancelled" in quote
    quote, _ = source_excerpt(text, {"freight"}, 70)
    assert "freight authorized" in quote


def test_same_title_cannot_borrow_the_old_speaker(agent):
    class Transcript:
        def segment(self, text):
            return [SourceUnit(0, len(text), role="planner")]

    agent.memory.ingest_document("East", "gate", version="1")
    agent.memory.build_catalog(adapter=Transcript())
    sid = agent.memory.ingest_document("West", "gate", version="2")[0]["source"]
    state = QueryState(read_guidance=True)
    ref = read_source(state, agent, sid, scope="document")
    assert not any(state.records[ref].units.values())


@pytest.mark.parametrize("enabled", [False, True])
def test_read_guidance_opt_in_controls_model_inputs(enabled):
    requests = []
    replies = iter([])

    def respond(messages):
        requests.append(json.dumps(messages))
        return next(replies)

    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(strict=False),
        **({"read_guidance": True} if enabled else {}),
    )
    try:
        source = agent.memory.ingest(
            "Check the sealed crate.", data=dict(entities=[], facts=[], events=[])
        )["source"]
        replies = iter([action("read_source", node_id=source), {"content": "Sealed."}])
        agent.chat("What about the crate?")
        assert agent.read_guidance is enabled
        assert ("Check already_read" in requests[0]) is enabled
        assert ("already_read" in requests[1]) is enabled
    finally:
        agent.memory.shutdown()
