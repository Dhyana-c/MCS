"""Final review of already-read originals, independent of provider and corpus."""

import json

import pytest

from mcs.core import provenance
from mcs.core.ranking import rerank_complementary
from mcs_agent.attention import Attention
from mcs_agent.focus import QueryState, Record


def add_read(state, body, *, title="log", padding=0):
    i = len(state.records) + 1
    sid = f"S{i:032x}"
    ref = f"R{i}"
    meta = dict(source=sid, document=title, chunk=i, coordinates="chunk", detail="x" * padding)
    header = f"[id:{sid}] {json.dumps(meta)}\n"
    with provenance.capture() as obs:
        provenance.record_span(sid, title, i, "chunk", 0, body, len(header))
    rec = Record("main", "read_source {}", header + body, observation=obs)
    state.records[ref] = rec
    state.cache[sid] = ref
    state.attention.observe("read_source", {}, ref, rec, state.events)
    return ref


@pytest.mark.parametrize("guidance", [True, False])
def test_review_covers_both_parts_despite_repeated_updates_and_noisy_title(guidance):
    state = QueryState(attention=Attention("warehouse inventory and dispatch"), guidance=guidance)
    add_read(state, "Parking closes early.", title="warehouse inventory dispatch")
    for i in range(5):
        add_read(state, f"Warehouse inventory unchanged at noon. Copy {i}.")
    dispatch = add_read(state, "Dispatch moved to Tuesday.")
    add_read(state, "The office will not open tomorrow.")
    state.prepare_review(final=True)
    assert dispatch in state.reviewing[:2]
    assert any("unchanged" in state.records[r].text for r in state.reviewing[:2])


def test_review_preserves_explicit_and_conclusion_evidence_without_guidance():
    state = QueryState(attention=Attention("物料采购"), guidance=False)
    for i in range(6):
        add_read(state, f"物料采购变更记录{i}。")
    keep = add_read(state, "单位为吨。")
    support = add_read(state, "含运费。")
    state.keep[keep] = None
    state.conclusions["cost"] = {"evidence": [support]}
    state.prepare_review(final=True)
    assert set(state.reviewing[:2]) == {keep, support}


@pytest.mark.parametrize(
    "question, lead, change",
    [
        ("渡轮停靠", "不收停车费。", "渡轮不再停靠南岸。"),
        ("shipment destination", "The lobby is not accessible. ", "Shipment destination is Oslo."),
    ],
)
def test_final_review_compacts_before_slicing_and_restores_at_raw_offset(question, lead, change):
    state = QueryState(attention=Attention(question))
    body = lead + "".join(f"row {i}. " for i in range(150)) + change
    ref = add_read(state, body, padding=900)
    state.prepare_review(final=True)
    item = json.loads(state.project(400))["observations"][0]
    assert lead.strip() in item["text"]
    assert change in item["relevant_excerpt"]
    assert len(item["text"]) + len(item["relevant_excerpt"]) <= 400
    raw = state.records[ref].text
    offset = item["next_offset"]
    assert state.visible[ref] == offset
    assert raw[:offset].endswith(item["text"].split("\n", 1)[1])
    assert len(raw[offset:]) == item["remaining_chars"]
    assert raw.endswith(body)


def test_bounded_ranking_considers_evidence_after_a_long_run_of_duplicates():
    docs = ["departures"] * 260 + ["arrivals"]
    assert set(rerank_complementary("departures arrivals", docs, str, top_k=2)) == {
        "departures",
        "arrivals",
    }


def test_final_review_can_find_a_change_inside_one_unpunctuated_line():
    state = QueryState(attention=Attention("revised pickup"))
    change = "revised pickup at gate C"
    ref = add_read(state, "not applicable " + "item 17 " * 170 + change)
    state.prepare_review(final=True)
    item = json.loads(state.project(480))["observations"][0]
    assert change in item.get("relevant_excerpt", "")
    restored = state.restore({"ref": ref, "offset": item["next_offset"]})
    assert restored.partition("\n")[2] == state.records[ref].text[item["next_offset"] :]


def test_folded_preview_keeps_the_late_update_without_changing_restore_coordinates():
    state = QueryState(attention=Attention("货架变更"))
    change = "货架变更至三楼。"
    body = "每日例行库存检查已结束。" * 15 + "月初核对。" * 120 + change
    ref = add_read(state, body, padding=900)
    rec = state.records[ref]
    rec.label = 'read_source {"node_id": "S1"}'
    assert rec.preview() != rec.text
    state.prepare_review(final=True)
    item = json.loads(state.project(360))["observations"][0]
    assert change in item["text"] + item.get("relevant_excerpt", "")
    assert state.visible[ref] == 0
    assert state.restore({"ref": ref}).endswith(body)


def test_complementary_ranking_respects_prior_coverage_and_unmatched_order():
    docs = ["harbor ferry", "harbor terminal ferry", "tram"]
    assert rerank_complementary("harbor ferry tram", docs, str, top_k=2, fixed_prefix=1) == [
        docs[0],
        docs[2],
    ]
    assert rerank_complementary("unrelated", docs, str) == docs
