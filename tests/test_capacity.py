import json

import pytest

from mcs.core import provenance
from mcs.core.capacity import line_bytes
from mcs.core.graph import Graph
from mcs.core.ingest import EXTRACT, RESOLVE
from mcs.core.request_budget import RequestBudget, TooLarge
from tests.graph_helpers import company, provider


def pages(g, center):
    return dict(g.store.rows("SELECT dst,page FROM neighborhood_pages WHERE src=?", center))


def test_incremental_personal_memory_across_restarts(tmp_path):
    path = tmp_path / "memory.db"
    calls = []

    def respond(payload):
        system, text = [m["content"] for m in payload["messages"]]
        calls.append(system)
        if system == RESOLVE:
            assert json.loads(text)[0]["candidates"]["k0"][0] == "小林"
            answer = {"matches": {"me": "k0"}}
        else:
            assert system == EXTRACT
            day, activity = text.split(" 小林喜欢")
            answer = dict(
                entities=[
                    dict(id="me", name="小林", quote="小林"),
                    dict(id="a", name=activity, quote=activity),
                ],
                facts=[
                    dict(text="小林喜欢" + activity, quote="小林喜欢" + activity, refs=["me", "a"])
                ],
                events=[dict(text=text, quote=text, refs=["me"], time=day, date=day)],
            )
        return {"content": json.dumps(answer, ensure_ascii=False)}

    for day, activity in enumerate(("游泳", "围棋"), 1):
        g = Graph(path, llm=provider(respond), budget=RequestBudget(strict=False))
        try:
            text = f"2026-05-0{day} 小林喜欢{activity}"
            (result,) = g.ingest_document(text, f"session-{day}", universe="personal")
            if day == 1:
                me = result["entities"]["me"]
                old_fact = result["facts"][0]
                old_event = result["events"][0]
            else:
                assert result["entities"]["me"] == me
                assert len(g.store.outgoing(me)) == 2
                assert "游泳" in g.read_source(old_fact)
                assert "游泳" in g.read_source(old_event)
                assert len(g.store.rows("SELECT id FROM events")) == 2
                assert len(g.evidence(me)) == 2
            assert g.ingest_document(text, f"session-{day}", universe="personal")[0]["duplicate"]
        finally:
            g.shutdown()
    assert calls == [EXTRACT, EXTRACT, RESOLVE]


def test_duplicate_parts_share_one_extraction_but_keep_both_sources(tmp_path):
    calls = []

    def respond(payload):
        calls.append(payload)
        return {"content": '{"entities":[],"facts":[],"events":[]}'}

    g = Graph(":memory:", llm=provider(respond), budget=RequestBudget(strict=False))
    try:
        g.ingest_documents(
            [("doc-a", "same text"), ("doc-b", "same text")],
            checkpoint=tmp_path / "jobs", workers=2, resolve_workers=2,
        )
        assert len(calls) == 1
        assert {row[0] for row in g.store.rows("SELECT doc FROM documents")} == {"doc-a", "doc-b"}
    finally:
        g.shutdown()


@pytest.mark.parametrize("bulk", [False, True])
def test_rechunk_before_manifest_without_charging_preview(tmp_path, bulk):
    sent = []

    def respond(payload):
        sent.append(payload)
        return {"content": '{"entities":[],"facts":[],"events":[]}'}

    text = "小明🙂说过的原话。" * 260
    path = tmp_path / "graph.db"
    budget = RequestBudget(window=4500, output=512, margin=256, strict=False)
    g = Graph(path, llm=provider(respond), budget=budget)
    try:
        if bulk:
            g.ingest_documents([("chat", text)], checkpoint=tmp_path / "jobs", workers=2)
        else:
            g.ingest_document(text, "chat")
        assert len(sent) > 1
        assert all(budget.cost(p) + budget.margin <= budget.window for p in sent)
        chunks = g.store.rows(
            "SELECT pos,body FROM documents JOIN source_locations ON id=source ORDER BY pos"
        )
        assert "".join(body for _, body in chunks) == text
        assert all(text.startswith(body, pos) for pos, body in chunks)
    finally:
        g.shutdown()
    g = Graph(path, llm=provider(respond), budget=RequestBudget(strict=False))
    try:
        before = len(sent)
        assert all(r["duplicate"] for r in g.ingest_document(text, "chat"))
        assert len(sent) == before
    finally:
        g.shutdown()


def test_partition_persists_and_rejects_unfit_neighbor_atomically(tmp_path):
    path = tmp_path / "graph.db"
    budget = RequestBudget(window=6500, output=500, margin=500)
    g = Graph(path, budget=budget)
    try:
        doc, data = company(65)
        result = g.ingest(doc, data=data, doc="one")
        key = result["entities"]["C"]
        plan = pages(g, key)
        assert max(plan.values()) >= 2
        assert set(plan) == {r["id"] for r in g.store.outgoing(key, -1)}
        assert not g.store.rows("SELECT 1 FROM cuts")
        with g.query_scope("company", ""), provenance.capture() as obs:
            g.associate(key)
        assert obs.pages == plan
        for page in set(plan.values()):
            rows = [
                s
                for k, s in zip(obs.ids, obs.neighborhood, strict=True)
                if k == key or plan[k] == page
            ]
            assert line_bytes("\n".join(rows)) <= budget.neighborhood_bytes
    finally:
        g.shutdown()
    g = Graph(path, budget=budget)
    try:
        assert pages(g, key) == plan
        doc, data = company(1)
        data["facts"][0]["text"] = "\\" * 700
        with pytest.raises(TooLarge, match="Indivisible"):
            g.ingest(doc, data=data, doc="two", bindings={"C": key})
        assert not g.store.rows("SELECT 1 FROM documents WHERE doc='two'")
        assert len(g.store.rows("SELECT id FROM events")) == 1
        assert pages(g, key) == plan
        assert not g.store.rows("SELECT * FROM dirty_centers")
        assert not g.store.rows("SELECT * FROM dirty_labels")
    finally:
        g.shutdown()


def test_bulk_ingest_quarantines_oversized_chunk_and_continues(tmp_path):
    doc, data = company(1)
    bad = json.loads(json.dumps(data))
    bad["facts"][0]["text"] = "x" * 3500
    calls = []

    def respond(payload):
        calls.append(1)
        return {"content": json.dumps(bad if len(calls) == 1 else data)}

    g = Graph(
        tmp_path / "bulk_cap.db",
        llm=provider(respond),
        budget=RequestBudget(window=4500, output=500, margin=500, strict=False),
    )
    try:
        state = g.ingest_documents(
            [("bad-doc", doc + " A"), ("ok-doc", doc + " B")],
            checkpoint=tmp_path / "jobs",
        )
        assert state["stored"] == 2
        assert state["rejected"] >= 1
        assert {r[0] for r in g.store.rows("SELECT doc FROM documents")} == {"bad-doc", "ok-doc"}
        assert list((tmp_path / "jobs" / "quarantine").glob("*.json"))
    finally:
        g.shutdown()


def test_precommit_updates_pages_for_undo_and_ambiguous_alias():
    g = Graph(":memory:", budget=RequestBudget(window=4500, output=500, margin=500))
    try:
        doc, data = company(38)
        result = g.ingest(doc, data=data)
        key = result["entities"]["C"]
        plan = pages(g, key)
        cut = g.propose(key)[0]
        g.store.apply_cuts([cut])
        assert len(pages(g, key)) == len(plan) - 1
        g.store.undo(key)
        assert pages(g, key) == plan
        g.ingest(
            "公司甲",
            doc="second",
            bindings={},
            data=dict(entities=[dict(id="C", name="公司甲", quote="公司甲")], facts=[], events=[]),
        )
        assert max(pages(g, key).values()) > max(plan.values())
    finally:
        g.shutdown()


def test_backfill_and_reopen_under_another_window(tmp_path):
    from mcs_agent.focus import Record

    path = tmp_path / "old.db"
    g = Graph(path)
    try:
        doc, data = company(95)
        center = g.ingest(doc, data=data)["entities"]["C"]
        assert not pages(g, center)
        expected = g.associate(center)
    finally:
        g.shutdown()

    g = Graph(path, budget=RequestBudget(window=6500, output=500, margin=500))
    try:
        count = g.repartition([center])[center]
        assert count >= 2 and g.associate(center) == expected
        with g.query_scope("q", ""), provenance.capture() as obs:
            text = g.associate(center)
        for target in (g.budget.neighborhood_bytes, 950):
            record = Record("main", "associate", text, observation=obs)
            assert record.split("R1", target, set())
            seen = []
            for group in record.groups:
                assert group.ids[0] == center
                assert line_bytes("\n".join(group.neighborhood)) <= target
                if target == g.budget.neighborhood_bytes:
                    assert len({obs.pages[key] for key in group.ids[1:]}) == 1
                seen.extend(group.ids[1:])
            assert sorted(seen) == sorted(obs.ids[1:])
    finally:
        g.shutdown()
    g = Graph(path)
    try:
        assert g.repartition([center]) == {}
        assert not pages(g, center)
    finally:
        g.shutdown()


def test_impossible_extraction_is_never_sent_or_registered():
    calls = []
    g = Graph(
        ":memory:",
        llm=provider(calls.append),
        budget=RequestBudget(window=1500, output=500, margin=300, strict=False),
    )
    try:
        with pytest.raises(TooLarge):
            g.ingest_document("短文", "x")
        assert not calls
        assert not g.store.rows("SELECT * FROM originals")
    finally:
        g.shutdown()
