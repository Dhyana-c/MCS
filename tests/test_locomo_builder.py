"""bench.locomo 对话式 ingest 建图测试（不调真实 LLM）。

覆盖：会话拼接格式、ingest 调用契约（``work_id`` / ``timestamp`` / ``chunk_id``）、
resume（db 已存在则跳过）、``work_id``→③b 门控（谈话中的事件落对话 universe、当下事件
落 ``__reality__``）。③b 抽取质量属真实 LLM 行为，由 conv-26 试点验收，不在此单测。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest

from bench.locomo.builder import (
    build_all_graphs,
    build_locomo_graph,
    format_session_text,
    ingest_doc_sessions,
    selfcheck_graph,
)
from bench.locomo.data import LoCoMoDoc, LoCoMoSession, LoCoMoTurn
from mcs.core.graph import Graph
from mcs.core.mcs import MCS
from mcs.entities.decisions import IngestInput


def _session(session_id: int, turns: list[tuple[str, str, str | None]], ts_iso: str = "2023-05-08T13:56:00") -> LoCoMoSession:
    return LoCoMoSession(
        session_id=session_id,
        datetime_raw="1:56 pm on 8 May, 2023",
        timestamp_iso=ts_iso,
        turns=[
            LoCoMoTurn(speaker=sp, text=txt, dia_id=f"D{session_id}:{i+1}",
                       session=session_id, caption=cap)
            for i, (sp, txt, cap) in enumerate(turns)
        ],
    )


def _doc(sample_id: str = "conv-26") -> LoCoMoDoc:
    return LoCoMoDoc(
        sample_id=sample_id, speaker_a="Sarah", speaker_b="Jessica",
        sessions=[
            _session(1, [("Sarah", "Hey Jess!", None), ("Jessica", "[shared image]", "a bowl")]),
            _session(2, [("Sarah", "I went to a group yesterday.", None)]),
        ],
    )


# ---------------------------------------------------------------------------
# format_session_text（纯函数）
# ---------------------------------------------------------------------------


class TestFormatSessionText:
    def test_prepends_time_and_speaker(self):
        s = _session(1, [("Sarah", "Hey Jess!", None)])
        text = format_session_text(s)
        assert text.startswith("[1:56 pm on 8 May, 2023] Sarah: Hey Jess!")

    def test_caption_appended_on_image_turn(self):
        s = _session(1, [("Jessica", "look", "a photo of a bowl")])
        text = format_session_text(s)
        assert text.endswith(" [shared image: a photo of a bowl]")

    def test_no_caption_suffix_on_plain_turn(self):
        s = _session(1, [("Sarah", "plain text", None)])
        assert "[shared image:" not in format_session_text(s)

    def test_multi_turn_joined_by_newline(self):
        s = _session(1, [("Sarah", "a", None), ("Jessica", "b", None)])
        text = format_session_text(s)
        assert text.count("\n") == 1
        assert text.split("\n")[0].startswith("[")

    def test_all_turns_share_session_time(self):
        s = _session(1, [("Sarah", "a", None), ("Jessica", "b", None)])
        text = format_session_text(s)
        for line in text.split("\n"):
            assert line.startswith("[1:56 pm on 8 May, 2023] ")


# ---------------------------------------------------------------------------
# ingest_doc_sessions（MagicMock mcs，验证调用契约）
# ---------------------------------------------------------------------------


class TestIngestDocSessions:
    def test_calls_ingest_once_per_session(self):
        mcs = MagicMock()
        mcs.ingest.return_value = MagicMock(work_event_nodes=[])
        doc = _doc()
        ingest_doc_sessions(mcs, doc)
        assert mcs.ingest.call_count == len(doc.sessions)

    def test_ingest_input_carries_work_id_and_timestamp(self):
        mcs = MagicMock()
        mcs.ingest.return_value = MagicMock(work_event_nodes=[])
        doc = _doc()
        ingest_doc_sessions(mcs, doc)
        first_call = mcs.ingest.call_args_list[0]
        args, kwargs = first_call
        inp = args[0]
        assert isinstance(inp, IngestInput)
        assert inp.work_id == doc.sample_id  # 启用 ③b
        assert inp.timestamp == "2023-05-08T13:56:00"  # 会话时间回填
        assert "[1:56 pm on 8 May, 2023] Sarah:" in inp.content  # 拼接文本

    def test_source_tracking_kwargs(self):
        mcs = MagicMock()
        mcs.ingest.return_value = MagicMock(work_event_nodes=[])
        doc = _doc()
        ingest_doc_sessions(mcs, doc)
        _, kwargs = mcs.ingest.call_args_list[0]
        assert kwargs["doc_id"] == doc.sample_id
        assert kwargs["chunk_id"] == "session_1"
        assert kwargs["section_title"] == doc.sample_id
        # 第二个会话 chunk_id 递增
        _, kwargs2 = mcs.ingest.call_args_list[1]
        assert kwargs2["chunk_id"] == "session_2"

    def test_returns_narrative_event_counts(self):
        mcs = MagicMock()
        mcs.ingest.side_effect = [
            SimpleNamespace(native_result=SimpleNamespace(event_ids=["T1", "T2"])),
            SimpleNamespace(native_result=SimpleNamespace(event_ids=[])),
        ]
        counts = ingest_doc_sessions(mcs, _doc())
        assert counts == [2, 0]

    def test_ingest_does_not_require_legacy_lifecycle(self):
        mcs = MagicMock()
        mcs.ingest.return_value = SimpleNamespace(native_result=SimpleNamespace(event_ids=[]))
        ingest_doc_sessions(mcs, _doc())
        assert not mcs.store.method_calls


# ---------------------------------------------------------------------------
# build_locomo_graph resume
# ---------------------------------------------------------------------------


class TestBuildLocomoGraphResume:
    def test_skips_existing_db(self, tmp_path):
        doc = _doc()
        db = tmp_path / f"locomo_{doc.sample_id}.db"
        db.write_bytes(b"")  # 模拟已建
        with patch("bench.locomo.builder._make_mcs") as mk:
            stats = build_locomo_graph(doc, db_dir=tmp_path)
        assert stats["skipped"] is True
        mk.assert_not_called()  # 跳过即不构造 MCS

    def test_force_rebuilds(self, tmp_path):
        doc = _doc()
        db = tmp_path / f"locomo_{doc.sample_id}.db"
        db.write_bytes(b"")
        with patch("bench.locomo.builder._make_mcs") as mk:
            fake = MagicMock()
            fake.ingest.return_value = SimpleNamespace(native_result=SimpleNamespace(event_ids=[]))
            mk.return_value = fake
            stats = build_locomo_graph(doc, db_dir=tmp_path, force=True)
        assert stats["skipped"] is False
        mk.assert_called_once()
        fake.shutdown.assert_called_once()

    def test_force_refuses_legacy_plugin_db(self, tmp_path):
        import sqlite3

        doc = _doc()
        db = tmp_path / f"locomo_{doc.sample_id}.db"
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE nodes(node_class TEXT)")
        conn.execute("CREATE TABLE edges(id TEXT)")
        conn.close()
        with patch("bench.locomo.builder._make_mcs") as mk:
            with pytest.raises(ValueError, match="Refusing to delete"):
                build_locomo_graph(doc, db_dir=tmp_path, force=True)
        assert db.exists()
        mk.assert_not_called()

    def test_builds_when_absent(self, tmp_path):
        doc = _doc()
        with patch("bench.locomo.builder._make_mcs") as mk:
            fake = MagicMock()
            fake.ingest.return_value = SimpleNamespace(native_result=SimpleNamespace(event_ids=["T1"]))
            mk.return_value = fake
            stats = build_locomo_graph(doc, db_dir=tmp_path)
        assert stats["skipped"] is False
        assert stats["sessions"] == 2
        assert stats["narrative_events_total"] == 2
        assert (tmp_path / f"locomo_{doc.sample_id}.db").exists() is False  # mock 不写真 db


def test_build_all_graphs_pilot_first(tmp_path):
    docs = [_doc("conv-30"), _doc("conv-26"), _doc("conv-41")]
    with patch("bench.locomo.builder._make_mcs") as mk:
        fake = MagicMock()
        fake.ingest.return_value = SimpleNamespace(native_result=SimpleNamespace(event_ids=[]))
        mk.return_value = fake
        stats = build_all_graphs(docs, db_dir=tmp_path, sample_ids={"conv-30", "conv-26"})
    # conv-26 试点排最前
    assert [s["sample_id"] for s in stats] == ["conv-26", "conv-30"]


# ---------------------------------------------------------------------------
# Native events: one validated extraction, explicit universe and evidence.
# ---------------------------------------------------------------------------


@pytest.fixture
def native_mcs():
    mcs = MCS(Graph(":memory:"))
    text = "Sarah went to a support group yesterday."
    data = {
        "entities": [
            {"id": "s", "name": "Sarah", "quote": "Sarah"},
            {"id": "g", "name": "support group", "quote": "support group"},
        ],
        "facts": [],
        "events": [
            {
                "text": text,
                "refs": ["s", "g"],
                "quote": text,
                "time": "yesterday",
                "date": None,
            }
        ],
    }
    mcs.graph.writer.ask = Mock(return_value=data)
    yield mcs
    mcs.shutdown()


class TestNativeEventUniverse:
    def test_work_id_places_native_events_in_work_universe(self, native_mcs):
        ctx = native_mcs.ingest(
            IngestInput(
                content="Sarah went to a support group yesterday.",
                work_id="conv-26",
                timestamp="2023-05-08T13:56:00",
            )
        )
        assert ctx.native_result.universe == "conv-26"
        rows = native_mcs.store.rows("SELECT universe FROM active_events")
        assert len(rows) == 2  # Extracted event + explicit structured event.
        assert {row[0] for row in rows} == {"conv-26"}

    def test_no_work_id_uses_reality_universe(self, native_mcs):
        ctx = native_mcs.ingest("Sarah went to a support group yesterday.")
        assert ctx.native_result.universe == "__reality__"
        rows = native_mcs.store.rows("SELECT universe FROM active_events")
        assert {row[0] for row in rows} == {"__reality__"}

    def test_events_share_atomic_source_evidence(self, native_mcs):
        ctx = native_mcs.ingest(
            IngestInput(content="Sarah went to a support group yesterday.", work_id="conv-26")
        )
        result = ctx.native_result
        for key in [*result.event_ids, result.structured_event_id]:
            evidence = native_mcs.graph.evidence(key)
            assert len(evidence) == 1
            assert evidence[0]["source"] == result.source_id


class TestSelfcheckGraph:
    def test_reports_narrative_and_ingest_counts(self, native_mcs):
        native_mcs.ingest(
            IngestInput(
                content="Sarah went to a support group yesterday.",
                work_id="conv-26",
                timestamp="2023-05-08T13:56:00",
            )
        )
        sc = selfcheck_graph(native_mcs, "conv-26")
        assert sc["narrative_events"] == 2
        assert sc["ingest_events"] == 0
        assert sc["sortable_ratio"] == 0.5
        assert set(sc["timestamp_samples"]) == {"2023-05-08T13:56:00", "yesterday"}
        assert sc["universe_ok"] is True

    def test_empty_graph_safe(self, native_mcs):
        sc = selfcheck_graph(native_mcs, "conv-empty")
        assert sc["narrative_events"] == 0
        assert sc["sortable_ratio"] == 0.0
        assert sc["universe_ok"] is True
