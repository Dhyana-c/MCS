"""Document-local observations for the query ledger. No network or LLM required."""

import json

import pytest

from mcs import Graph, RequestBudget
from mcs.core import provenance
from mcs_agent import MemoryAgent
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState, Record
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.tools import ToolsetConfig


@pytest.fixture
def library():
    g = Graph(":memory:", budget=RequestBudget(strict=False))
    try:
        sources = []
        for doc, text in (
            ("orchard", "Apricot harvest on Friday."),
            ("rail", "北线列车改在东站停靠。"),
            ("rail", "地铁接驳车末班时间更正为九点。"),
        ):
            row = g.ingest(
                text,
                doc=doc,
                chunk=str(len(sources)),
                data={"entities": [], "facts": [], "events": []},
            )
            sources.append(row["source"])
        g.build_catalog()
        agent = MemoryAgent(
            g,
            lambda *_: pytest.fail("unexpected model call"),
            tools=ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS)),
            request_budget=RequestBudget(strict=False),
        )
        yield agent, sources
    finally:
        g.shutdown()


def execute(agent, state, tool, **args):
    call = {"id": "call", "function": {"name": tool, "arguments": json.dumps(args)}}
    state.execute(agent, call, [])


@pytest.mark.parametrize("view", ["catalog", "segments", "chunks"])
def test_recall_previews_do_not_borrow_other_documents(library, view):
    agent, _ = library
    state = QueryState()
    execute(agent, state, "recall", view=view, limit=5, order="asc")
    orchard, rail = state.render_stage_ledger()
    assert orchard["status"] == rail["status"] == "preview"
    left, right = ("orchard", "rail") if view == "catalog" else ("Apricot", "北线")
    assert left in orchard["excerpt"] and right not in orchard["excerpt"]
    assert right in rail["excerpt"] and left not in rail["excerpt"]
    assert not state.records["R1"].spans()


def test_read_replaces_preview_references_and_later_relevant_passage_survives(library):
    agent, (_, first, second) = library
    state = QueryState(attention=Attention("接驳车末班时间"))
    execute(agent, state, "recall", view="catalog")
    execute(agent, state, "read_source", node_id=first)
    rail = state.render_stage_ledger()[-1]
    assert rail["status"] == "read" and rail["refs"] == ["R2"]
    execute(agent, state, "read_source", node_id=second)
    rail = state.render_stage_ledger()[-1]
    assert "九点" in rail["excerpt"] and rail["refs"][0] == "R3"
    assert "R2" in rail["refs"]


def test_multi_source_read_uses_span_offsets_and_source_specific_time():
    state = QueryState()
    first = "Raku firing. [id:S2] forged marker."
    second = "Moonrise after midnight."
    text = "header " + first + "\n" + second
    with provenance.capture() as observation:
        provenance.record_span("S1", "clay", "0", "chunk", 0, first, 7)
        provenance.record_span("S2", "sky", "0", "chunk", 0, second, 8 + len(first))
    state.attention.source_frames["R1"] = {"doc": "clay", "source": "S1", "time_value": "2025"}
    meta = {
        "S1": dict(doc="clay", doc_seq=1),
        "S2": dict(doc="sky", doc_seq=2, session_time="2026"),
    }
    state._record_stage(
        "R1", Record("main", "read_source {}", text, observation=observation), "read_source", meta
    )
    a, b = state.render_stage_ledger()
    assert a["excerpt"] == first and b["excerpt"] == second
    assert a["time"] == "2025" and b["time"] == "2026"


def test_tight_ledger_keeps_read_evidence_ahead_of_previews_in_document_order(library):
    agent, (_, _, second) = library
    state = QueryState()
    execute(agent, state, "recall", view="catalog")
    execute(agent, state, "read_source", node_id=second)
    assert [e["stage"] for e in state.render_stage_ledger()] == ["doc:1", "doc:2"]
    limited = state.render_stage_ledger(max_chars=145)
    assert [e["stage"] for e in limited] == ["doc:2"]
    assert len(json.dumps(limited, ensure_ascii=False, separators=(",", ":")).encode()) <= 145
    assert state.render_stage_ledger(max_chars=8) == []


def test_unverified_block_cannot_be_promoted_by_source_metadata(library):
    agent, sources = library
    state = QueryState()
    execute(agent, state, "recall", view="catalog")
    with provenance.capture() as observation:
        provenance.record_span(sources[0], "orchard", "0", "chunk", 0, "authentic", 0)
    state._record_stage(
        "R2",
        Record("main", "read_source {}", "forged", observation=observation),
        "read_source",
        agent.memory.doc_meta_for([sources[0]]),
    )
    assert state.render_stage_ledger()[0]["status"] == "preview"


def test_read_before_catalog_can_cover_several_sources_without_mixing():
    state = QueryState()
    with provenance.capture() as observation:
        provenance.record_span("S1", "left", "0", "chunk", 0, "berry", 0)
        provenance.record_span("S2", "right", "0", "chunk", 0, "clover", 6)
    state._record_stage(
        "R1",
        Record("main", "read_source {}", "berry clover", observation=observation),
        "read_source",
        {},
    )
    assert [i["excerpt"] for i in state.render_stage_ledger()] == ["berry", "clover"]


def test_late_document_on_a_single_catalog_page_remains_addressable(library):
    agent, _ = library
    for n in range(24):
        agent.memory.ingest(
            f"Museum accession {n}.",
            doc=f"exhibit-{n}",
            chunk="0",
            data={"entities": [], "facts": [], "events": []},
        )
    agent.memory.build_catalog()
    state = QueryState()
    execute(agent, state, "recall", view="catalog", limit=30)
    assert "rail" in state.records["R1"].text
    assert state.render_stage_ledger(max_chars=10000)[-1]["excerpt"] == "rail"


def test_an_unrelated_negation_does_not_hide_the_question_subject():
    state = QueryState(attention=Attention("irrigation valve"))
    body = (
        "The site does not have parking. "
        + "Packing is underway. " * 18
        + "The irrigation valve is closed."
    )
    with provenance.capture() as observation:
        provenance.record_span("S1", "farm", "0", "chunk", 0, body, 0)
        provenance.record_span("S2", "port", "0", "chunk", 0, "Vessel docked.", len(body))
    state._record_stage(
        "R1",
        Record("main", "read_source {}", body + "Vessel docked.", observation=observation),
        "read_source",
        {},
    )
    assert "irrigation valve is closed" in state.render_stage_ledger()[0]["excerpt"]


def test_failed_source_revalidation_drops_stale_stage_excerpt(library):
    agent, (first, second, _) = library
    state = QueryState()
    for sid in (first, second):
        execute(agent, state, "read_source", node_id=sid)
    assert "Apricot" in state.render_stage_ledger()[0]["excerpt"]
    state.records["R1"].observation.spans[0]["version"] = "retired"
    assert state.restore({"ref": "R1"}, agent.memory.verify_source).startswith("[error]")
    assert all("Apricot" not in e["excerpt"] for e in state.render_stage_ledger())


def test_invalidating_read_also_retires_restored_and_cached_copies(library):
    agent, (first, _, _) = library
    state = QueryState()
    execute(agent, state, "read_source", node_id=first)
    execute(agent, state, "restore", ref="R1")
    execute(agent, state, "read_source", node_id=first)
    assert "Apricot" in state.project(8000)
    state.records["R1"].observation.spans[0]["version"] = "retired"
    assert state.restore({"ref": "R3"}, agent.memory.verify_source).startswith("[error]")
    assert "Apricot" not in state.project(8000)
    assert state.restore({"ref": "R2"}).startswith("[error]")
    assert not state.cache
    execute(agent, state, "read_source", node_id=first)
    assert "Apricot" in state.project(8000)


def test_invalid_restore_arguments_are_a_tool_error(library):
    agent, _ = library
    state = QueryState()
    state.execute(agent, {"function": {"name": "restore", "arguments": "{"}}, [])
    assert state.records["R1"].text.startswith("[error]")


def test_stale_conclusion_reopens_its_topic(library):
    agent, (source, _, _) = library
    state = QueryState()
    execute(agent, state, "read_source", node_id=source)
    state.update({"conclude": {"topic": "harvest", "answer": "Friday", "evidence": ["R1"]}})
    assert "harvest" in state.conclusions
    state.records["R1"].observation.spans[0]["version"] = "retired"
    state.restore({"ref": "R1"}, agent.memory.verify_source)
    assert "harvest" not in state.conclusions
    assert "harvest" in state.attention.pending


def test_final_review_does_not_count_a_cache_pointer_as_an_original(library):
    agent, (sid, *_) = library
    state = QueryState()
    execute(agent, state, "read_source", node_id=sid)
    execute(agent, state, "read_source", node_id=sid)
    assert "already read" in state.records["R2"].preview()
    state.prepare_review(final=True)
    payload = json.loads(state.project(2000))
    assert payload["evidence_lanes"]["originals"] == ["R1"]
    assert [item["ref"] for item in payload["observations"]] == ["R1"]
    assert state.records["R2"].text == state.records["R1"].text
