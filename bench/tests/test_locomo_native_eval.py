"""Offline seam tests for the official native LoCoMo runner."""

from types import SimpleNamespace

import pytest

from bench.locomo.native_eval import (
    official_score,
    ranges_for_turns,
    read_turn_ids,
    select_questions,
    sessions,
)
from mcs.core.graph import Graph


def test_official_source_coordinates_and_question_selection():
    raw = {
        "sample_id": "test",
        "conversation": {
            "session_1_date_time": "1:00 pm on 2 May, 2023",
            "session_1": [
                {"speaker": "Alice", "text": "I enjoy cycling.", "dia_id": "D1:1"},
                {
                    "speaker": "Bob",
                    "text": "I enjoy cycling.",
                    "dia_id": "D1:2",
                    "blip_caption": "a bicycle",
                },
            ],
        },
        "qa": [{"question": str(i), "category": 1 + i % 5} for i in range(20)],
    }
    docs = list(sessions(raw))
    assert "Bob: I enjoy cycling. [shared image: a bicycle]" in docs[0][1]
    turn_ranges = ranges_for_turns(docs)
    assert len(turn_ranges["session_1"]) == 2
    selected = select_questions(raw, 10, 42)
    assert selected == select_questions(raw, 10, 42)
    assert {q["category"] for _, q in selected} == set(range(1, 6))

    g = Graph(":memory:")
    try:
        name, text, _ = docs[0]
        # Preserve a source without making semantic claims.
        g.ingest_document(text, name) if g.writer.llm else None
        from mcs.core import provenance

        original, doc = provenance.manifest(g.store, text, name, "__reality__", None, [text])
        r = g.ingest(
            text, doc=doc, data={"entities": [], "facts": [], "events": []}, location=(original, 0)
        )
        with provenance.capture() as obs:
            g.read_source(r["source"], scope="document")
        trace = SimpleNamespace(observations={"R1": {"tool": "read_source", "spans": obs.spans}})
        assert read_turn_ids(g, trace, turn_ranges) == (["D1:1", "D1:2"], ["D1:1", "D1:2"])
    finally:
        g.shutdown()


def test_official_score_rules():
    pytest.importorskip("nltk")
    assert official_score("The dogs", {"category": 4, "answer": "dog"}) == 1
    assert official_score("Bob, Alice", {"category": 1, "answer": "Alice, Bob"}) == 1
    assert official_score("cycling", {"category": 3, "answer": "cycling; swimming"}) == 1
    assert official_score("It was not mentioned.", {"category": 5}) == 1
    assert official_score("I cannot tell.", {"category": 5}) == 0


def test_format_only_receives_question_and_answer():
    import json

    from bench.locomo.answer_format import LoCoMoAnswerFormatter
    from mcs.core.request_budget import RequestBudget

    calls = []

    class Formatter:
        def chat(self, messages, tools):
            calls.append(messages)
            assert tools == []
            return SimpleNamespace(
                content="2022", trace=SimpleNamespace(token_usage=SimpleNamespace(total_tokens=42))
            )

    assert LoCoMoAnswerFormatter(Formatter(), RequestBudget(strict=False))(
        "When?", "In 2022 [R1]."
    ) == (
        "2022",
        42,
    )
    assert json.loads(calls[0][1]["content"]) == {"question": "When?", "answer": "In 2022 [R1]."}


def test_speaker_identity_preserves_utterances_and_scope():
    raw = {
        "sample_id": "conversation-1",
        "conversation": {
            "speaker_a": "Alice",
            "speaker_b": "Bob",
            "session_1_date_time": "1:00 pm on 2 May, 2023",
            "session_1": [
                {"speaker": "Alice", "text": "I met another Bob.", "dia_id": "D1:1"},
                {"speaker": "Bob", "text": "I like cycling.", "dia_id": "D1:2"},
            ],
            "session_2_date_time": "1:00 pm on 3 May, 2023",
            "session_2": [
                {
                    "speaker": "Bob",
                    "text": "I painted a picture.",
                    "dia_id": "D2:1",
                    "blip_caption": "a boat",
                },
            ],
        },
    }
    layouts = {}
    docs = list(sessions(raw, speaker_identity=True, chunk_chars=155, layouts=layouts))
    assert len(layouts["session_1"]) == 2
    assert all(
        part.startswith("Conversation conversation-1, participants P1=Alice, P2=Bob.\n")
        and len(part) <= 155
        for parts in layouts.values()
        for part in parts
    )
    assert all(
        "Conversation conversation-1, participants P1=Alice, P2=Bob." in body for _, body, _ in docs
    )
    assert "Speaker P1 (Alice): I met another Bob." in docs[0][1]
    assert "Speaker P2 (Bob): I painted a picture. [shared image: a boat]" in docs[1][1]
    positions = ranges_for_turns(docs)
    for doc, body, turns in docs:
        for (_, start, end), turn in zip(positions[doc], turns, strict=True):
            assert body[start:end] == turn.text
    from mcs.core import provenance
    from mcs.stores.graph_store import REALITY

    g = Graph(":memory:")
    try:
        for doc, body, _ in docs:
            provenance.manifest(g.store, body, doc, REALITY, None, layouts[doc])
            parts, _, _ = g._document_parts(body, doc, REALITY, 155, None)
            assert parts == layouts[doc]
    finally:
        g.shutdown()


def test_strict_participant_rule_only_rewrites_entity_resolution(tmp_path, monkeypatch):
    import json

    from bench.locomo.native_eval import SpeakerIdentityModel, participant_resolve_prompt
    from mcs.core.ingest import EXTRACT, RESOLVE

    monkeypatch.setenv("MCS_API_KEY", "offline-test")
    args = SimpleNamespace(
        model="test", base_url="http://localhost", folder=tmp_path, cap=500000, window=50000
    )
    addendum = participant_resolve_prompt(
        {"conversation": {"speaker_a": "Alice", "speaker_b": "Bob"}}
    )
    llm = SpeakerIdentityModel(args, addendum)
    entity_messages = [
        {"role": "system", "content": RESOLVE},
        {
            "role": "user",
            "content": json.dumps(
                [{"id": "a", "item": {"name": "Alice"}, "candidates": {"k0": ["Alice", ""]}}]
            ),
        },
    ]
    result = llm.prepare_payload(entity_messages, [])
    assert result["messages"][0]["content"] == RESOLVE + addendum
    assert entity_messages[0]["content"] == RESOLVE
    fact_messages = [
        {"role": "system", "content": RESOLVE},
        {
            "role": "user",
            "content": json.dumps(
                [
                    {
                        "id": "0",
                        "item": "Alice likes cycling",
                        "candidates": {"k0": "Alice likes cycling"},
                    }
                ]
            ),
        },
    ]
    assert llm.prepare_payload(fact_messages, [])["messages"] == fact_messages
    extract_messages = [
        {"role": "system", "content": EXTRACT},
        {"role": "user", "content": "Alice likes cycling."},
    ]
    assert llm.prepare_payload(extract_messages, [])["messages"] == extract_messages


def test_extraction_cache_reuse_verifies_exact_source(tmp_path):
    import hashlib

    from bench.locomo.native_eval import reuse_extraction_cache
    from mcs.core.checkpoint import write

    source = tmp_path / "old"
    cache = source / "build" / "cache"
    cache.mkdir(parents=True)
    config = dict(
        data_sha="data",
        sample="conv-1",
        model="test",
        base_url="test",
        chunk=1400,
        caption="original blip_caption",
        code="code",
        speaker_identity=True,
    )
    write(source / "config.json", config)
    write(source / "build.json", {"result": {"remaining": 0, "index_ready": True}})
    body = "Alice likes cycling."
    name = hashlib.sha256(body.encode()).hexdigest() + ".json"
    data = {"entities": [{"id": "a", "name": "Alice", "quote": "Alice"}], "facts": [], "events": []}
    write(cache / name, data)
    dest = tmp_path / "new"
    reuse_extraction_cache(source, dest, {"session_1": [body]}, config)
    assert (dest / name).read_bytes() == (cache / name).read_bytes()
    with pytest.raises(ValueError, match="Incompatible extraction cache"):
        reuse_extraction_cache(source, dest, {"session_1": [body]}, {**config, "sample": "conv-2"})


def test_extraction_profile_changes_only_extraction_payload(tmp_path, monkeypatch):
    from bench.locomo.extraction_probe import (
        ALIAS_DEFINITION_PROMPT,
        ALIAS_RULE,
        BASELINE_EXTRACT,
        DIALOGUE_FORMAT_PROMPT,
        DIALOGUE_FORMAT_RULE,
        ENTITY_OWNERSHIP_PROMPT,
        ENTITY_OWNERSHIP_RULE,
        LANGUAGE_RULE,
        ExtractionProfileModel,
    )
    from mcs.core.ingest import EXTRACT, RESOLVE

    monkeypatch.setenv("MCS_API_KEY", "offline-test")
    args = SimpleNamespace(
        model="test",
        base_url="http://localhost",
        folder=tmp_path,
        cap=500000,
        window=50000,
    )
    model = ExtractionProfileModel(args, BASELINE_EXTRACT + ALIAS_RULE + LANGUAGE_RULE)
    messages = [
        {"role": "system", "content": EXTRACT},
        {"role": "user", "content": "Alice: Hey Bob!"},
    ]
    payload = model.prepare_payload(messages, [])
    assert payload["messages"][0]["content"] == BASELINE_EXTRACT + ALIAS_RULE + LANGUAGE_RULE
    assert payload["messages"][1] == messages[1]
    assert messages[0]["content"] == EXTRACT
    resolve = [{"role": "system", "content": RESOLVE}, {"role": "user", "content": "[]"}]
    assert model.prepare_payload(resolve, [])["messages"] == resolve
    model = ExtractionProfileModel(args, ENTITY_OWNERSHIP_PROMPT)
    assert model.prepare_payload(messages, [])["messages"][0]["content"] == ENTITY_OWNERSHIP_PROMPT
    assert ENTITY_OWNERSHIP_PROMPT.replace(ENTITY_OWNERSHIP_RULE, "", 1) == BASELINE_EXTRACT
    assert ENTITY_OWNERSHIP_PROMPT.index(ENTITY_OWNERSHIP_RULE) < ENTITY_OWNERSHIP_PROMPT.index(
        '{"entities"'
    )
    assert ALIAS_DEFINITION_PROMPT == EXTRACT
    assert DIALOGUE_FORMAT_PROMPT.replace(DIALOGUE_FORMAT_RULE, "", 1) == EXTRACT
    assert model.prepare_payload(resolve, [])["messages"] == resolve


def test_extraction_diagnostics_catches_cross_alias_and_language_drift(tmp_path):
    from bench.locomo.extraction_probe import alias_map, cache_name, diagnostics
    from mcs.core.checkpoint import write

    text = "Alice: Hey Bee! Bob: I like art."
    labels = alias_map({"speaker_a": "Alice", "speaker_b": "Bob"}, ["Bob=Bee"])
    data = dict(
        entities=[
            {
                "id": "a",
                "name": "Alice",
                "quote": "Alice",
                "description": "说话者",
                "aliases": ["Bee"],
            },
            {
                "id": "b",
                "name": "Bob",
                "quote": "Bob",
                "description": "a speaker",
                "aliases": ["Bee"],
            },
        ],
        facts=[],
        events=[],
    )
    write(tmp_path / cache_name(text), data)
    counts, problems = diagnostics([text], tmp_path, labels)
    assert counts["participant_alias_conflicts"] == 1
    assert counts["participant_alias_known"] == 1
    assert counts["aliases_absent"] == 0
    assert counts["entities_description_cjk"] == 1
    assert problems[0]["entity"] == "Alice"


def test_alias_links_bind_to_explicit_entity_id(monkeypatch):
    from bench.locomo.extraction_probe import AliasLinkWriter
    from mcs.core.ingest import EXTRACT, Writer

    data = {
        "entities": [
            {"id": "a", "name": "Alice", "aliases": ["Bee"]},
            {"id": "b", "name": "Bob"},
        ],
        "alias_assignments": [
            {"entity_id": "b", "alias": "Bee", "quote": "Bob, nicknamed Bee"},
            {"entity_id": "c", "alias": "Bee", "quote": "Bob, nicknamed Bee"},
            {"entity_id": "a", "alias": "Bobby", "quote": "Alice spoke"},
        ],
    }
    monkeypatch.setattr(Writer, "ask", lambda *args: data)
    writer = object.__new__(AliasLinkWriter)
    result = writer.ask(EXTRACT, "Alice spoke to Bob, nicknamed Bee")
    assert result["entities"][0]["aliases"] == []
    assert result["entities"][1]["aliases"] == ["Bee"]
