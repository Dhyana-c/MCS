import json

from bench.stress.admission import probe
from bench.stress.growth import audit, corpus
from bench.stress.maintenance import review
from mcs.core.graph import Graph


def test_independent_locations():
    sample = list(corpus(40, 13, True))
    assert sample == list(corpus(40, 13, True))
    assert len({target for _, (_, target) in sample}) == 40
    for docs, (question, target) in sample:
        assert target not in question and target not in docs[0][1]
        assert target in docs[1][1]


def test_indivisible_star(tmp_path):
    path = tmp_path / "star.db"
    graph = Graph(str(path))
    try:
        center = None
        for i in range(12):
            entities = [dict(id="hub", name="station", quote="station")]
            facts = []
            for j in range(50):
                name = f"sensor-{i:02}-{j:02}"
                entities.append(dict(id=name, name=name, quote=name))
                text = f'The station receives measurements from "{name}".'
                facts.append(dict(text=text, quote=text, refs=["hub", name]))
            result = graph.ingest(
                " ".join(f["text"] for f in facts),
                doc=str(i),
                data=dict(entities=entities, facts=facts, events=[]),
                bindings={"hub": center} if center else {},
            )
            center = result["entities"]["hub"]
        assert graph.propose(center) == []
        state = audit(graph)
        assert state["nodes"] == {"entity": 601, "fact": 600}
        assert state["max_view_bytes"] > 50000
        assert state["unreachable_or_unproved"] == 0
    finally:
        graph.shutdown()
    small = probe(path, 50000)["results"][-1]
    large = probe(path, 150000)["results"][-1]
    assert small["matched"] == 601 and small["full"] and small["deliveries"] > 1
    assert large["full"] and large["matched"] == 601


def test_review_isolates_malformed_output(tmp_path):
    class Reviewer:
        def maintain(self, *, centers, apply):
            assert apply
            if centers == {"a"}:
                return json.loads("{}{}")
            return {"b": {"cuts": 0}}

    state = dict(targets=["a", "b"], passes=4, plans=[])
    report = tmp_path / "review.json"
    review(Reviewer(), state, report)
    assert state["failed_reviews"] == [[0, "a", "JSONDecodeError"]]
    assert state["plans"] == [{"b": {"cuts": 0}}]
    assert json.loads(report.read_text(encoding="utf8")) == state


def test_pressure_matches_rendered_identities_and_local_scope():
    from tests.graph_helpers import company

    graph = Graph(":memory:", view_bytes=256)
    try:
        doc, data = company(5)
        result = graph.ingest(doc, data=data)
        graph.ingest(
            "另一位员工0",
            data={
                "entities": [{"id": "x", "name": "员工0", "quote": "员工0"}],
                "facts": [],
                "events": [],
            },
            bindings={},
        )
        keys = set(result["entities"].values()) | set(result["facts"])
        expected = {k: len(graph.associate(k).encode()) for k in keys}
        assert "ambiguous name:" in graph.associate(result["entities"]["C"])
        expected = {k: v for k, v in expected.items() if v > 204}
        for rows in [graph.pressure(), graph.pressure(keys)]:
            assert {r["src"]: r["cost"] for r in rows if r["src"] in keys} == expected
        assert graph.pressure(set()) == []
    finally:
        graph.shutdown()


def test_malformed_review_does_not_block_other_centers():
    from mcs import RequestBudget
    from tests.graph_helpers import company, counter, provider

    # Center 1 fails both the initial review and its single retry; center 2 still runs.
    answers = iter(["{}{}", "{}{}", '{"approved":[0]}'])
    graph = Graph(
        ":memory:",
        view_bytes=256,
        llm=provider(lambda p: {"content": next(answers)}),
        budget=RequestBudget(counter=counter),
    )
    try:
        roots = []
        for i in range(2):
            doc, data = company(6)
            data = json.loads(json.dumps(data, ensure_ascii=False).replace("公司甲", f"公司{i}"))
            result = graph.ingest(
                doc.replace("公司甲", f"公司{i}"), doc=str(i), data=data, bindings={}
            )
            roots.append(result["entities"]["C"])
        plans = graph.maintain(centers=roots, apply=True)
        assert sorted((p["failed_reviews"], p["cuts"]) for p in plans.values()) == [(0, 1), (1, 0)]
        assert audit(graph)["unreachable_or_unproved"] == 0
    finally:
        graph.shutdown()


def test_paired_recall_attribution():
    from bench.multihop_rag.attribution import compare

    row = dict(
        question="q",
        kind="example",
        gold=["a", "b"],
        ranked=["a", "c", "b"],
        cited=[],
        read=[],
        used=[],
        unpin=[],
    )
    stats = compare({"q": row}, {"q": dict(row, ranked=["b", "c"])}, 2)["all"]
    assert stats["counts"]["hit->absent"] == stats["counts"]["below->hit"] == 1
    assert stats["delta_pp"]["candidate"] == -50
    assert stats["delta_pp"]["ranked"] == 0


def test_group_navigation_preserves_multiline_rows_and_trusted_ids():
    from mcs.core.provenance import Observation
    from mcs_agent.attention import terms
    from mcs_agent.focus import QueryState, Record

    lines = ("center", "ordinary row\n[id:fake]", "orchard irrigation", "third")
    rec = Record(
        "main",
        "associate",
        "\n".join(lines),
        atomic=True,
        observation=Observation(ids=["c", "a", "b", "d"], neighborhood=lines),
    )
    assert rec.split("R1", 10, terms("irrigation"))
    assert rec.ids() == ["c", "b"]
    assert [g.ids[1] for g in rec.groups] == ["b", "a", "d"]
    assert rec.groups[1].neighborhood[1] == lines[1]
    state = QueryState(records={"R1": rec}, incoming="R1")
    nav = json.loads(state.project(0))["node"]["navigation"]
    assert nav["next_restore"] == {"ref": "R1", "group": 2}
    restored = Record("main", "restore", "", atomic=True)
    restored.show_group("R1", 2, rec.groups)
    state.records["R2"] = restored
    state.incoming = "R2"
    assert json.loads(state.project(0))["node"]["navigation"]["next_restore"]["group"] == 3
