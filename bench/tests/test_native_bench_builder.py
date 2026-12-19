"""Native MultiHop benchmark builder regression tests; no external model calls."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from bench.multihop_rag.builder import _attach_llm_recorder, build_shared_graph
from bench.multihop_rag.data import MultiHopDoc
from mcs import MCS, Graph


def _offline_factory(calls: list[str]):
    def build(_llm, db_path, **kwargs):
        mcs = MCS(Graph(db_path))

        def complete(_system, user):
            calls.append(user)
            title = user.split(":", 1)[0]
            data = {
                "entities": [
                    {"id": "title", "name": title, "quote": title},
                    {"id": "alpha", "name": "Alpha", "quote": "Alpha"},
                ],
                "facts": [{"text": user, "refs": ["title", "alpha"], "quote": user}],
                "events": [],
            }
            return json.dumps(data, ensure_ascii=False), None

        mcs.graph.writer.complete = complete
        if kwargs.get("record_path"):
            _attach_llm_recorder(mcs, kwargs["record_path"])
        return mcs

    return build


def test_shared_graph_resume_and_call_recording(tmp_path):
    db = tmp_path / "graph.db"
    records = tmp_path / "calls.jsonl"
    doc = MultiHopDoc("DocA", "Alpha and Beta share a fact.")
    calls: list[str] = []

    with patch("bench.multihop_rag.builder._make_mcs", side_effect=_offline_factory(calls)):
        mcs = build_shared_graph([doc], db_path=str(db), record_path=str(records))
        try:
            assert len(calls) == 1
            assert len(mcs.store.rows("SELECT id FROM documents")) == 1
        finally:
            mcs.shutdown()

        # A fresh process reuses the committed source and performs no extraction.
        mcs = build_shared_graph([doc], db_path=str(db), record_path=str(records))
        mcs.shutdown()

    assert len(calls) == 1
    rows = [json.loads(line) for line in records.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["user"] == calls[0]
    assert json.loads(rows[0]["raw"])["entities"][0]["name"] == "DocA"
    assert rows[0]["usage"] is None
    assert rows[0]["latency_ms"] >= 0


def test_shared_graph_rejects_changed_source_before_extracting(tmp_path):
    db = tmp_path / "graph.db"
    original = MultiHopDoc("DocA", "Alpha and Beta share a fact.")
    calls: list[str] = []

    with patch("bench.multihop_rag.builder._make_mcs", side_effect=_offline_factory(calls)):
        mcs = build_shared_graph([original], db_path=str(db))
        mcs.shutdown()
        changed = MultiHopDoc("DocA", "Alpha and Beta now have different text.")
        with pytest.raises(ValueError, match="Changed source"):
            mcs = build_shared_graph([changed], db_path=str(db))
            mcs.shutdown()

    assert len(calls) == 1
