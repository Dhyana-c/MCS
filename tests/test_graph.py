"""Offline integration tests. The fake provider replaces only the SDK transport."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mcs import Cut, Graph
from mcs.core.ingest import interval
from mcs.core.request_budget import BudgetError, RequestBudget, TooLarge, guard, request_scope
from mcs.stores.graph_store import REALITY
from mcs_agent import create_agent
from mcs_agent.graph_tools import build_native_tools
from tests.graph_helpers import action, company, counter, provider


@pytest.fixture
def graph(tmp_path):
    g = Graph(tmp_path / "test.db")
    yield g
    g.shutdown()


def test_directional_compression_and_replay(graph):
    doc, data = company()
    result = graph.ingest(doc, data=data)
    src = result["entities"]["C"]
    employee = result["entities"]["0"]
    job = result["facts"][1]
    plans = graph.propose(src)
    assert len(plans) == 5
    graph.store.apply_cuts(plans)
    assert len(graph.store.outgoing(src)) == 1
    assert len(graph.store.outgoing(src, complete=True)) == 6
    assert len(graph.store.path(src, employee)) == 5
    assert graph.store.path(employee, src) == (employee, job, src)
    assert len(graph.store.path(src, job)) == 6
    assert graph.ingest(doc, data=data)["duplicate"]
    graph.ingest(doc, doc="copy", data=data, bindings=result["entities"])
    assert len(graph.store.outgoing(src)) == 1
    assert "员工0属于公司甲" in graph.read_source(job)
    assert graph.store.undo(src) == 5
    assert len(graph.store.outgoing(src)) == 6


def test_random_event_sampling_keeps_original_and_survives_compaction(graph):
    doc, data = company()
    for i in range(1, 9):
        text = f"员工0于2024年{i}月参加会议，备注：并未离职。"
        doc += "\n" + text
        data["events"].append(
            {
                "text": "遗漏了否定的模型摘要",
                "quote": text,
                "refs": ["0"],
                "time": f"2024年{i}月",
                "date": f"2024-{i:02d}",
            }
        )
    result = graph.ingest(doc, data=data)
    person = result["entities"]["0"]
    rows = graph.store.sample_events(person, 100)
    assert len(rows) == 9
    assert len({r["id"] for r in rows}) == 9
    assert all(r["content"] in doc for r in rows)
    assert len(graph.store.sample_events(person)) == 5
    assert "并未离职" in graph.events_for(person, 100)
    assert graph.events_for(result["entities"]["1"]) == "(none)"
    with pytest.raises(ValueError):
        graph.events_for(result["facts"][0])
    with pytest.raises(sqlite3.IntegrityError), graph.store.write() as db:
        db.execute("UPDATE events SET content='summary'")
    graph.store.apply_cuts(graph.propose(result["entities"]["C"]))
    assert {tuple(r) for r in rows} == {tuple(r) for r in graph.store.sample_events(person, 100)}
    # Use deterministic sort keys to ensure selection happens before LIMIT.
    graph.store.db.create_function("random", 0, iter(range(9)).__next__)
    first = graph.store.sample_events(person, 1)[0]["id"]
    graph.store.db.create_function("random", 0, iter(range(9, 0, -1)).__next__)
    assert graph.store.sample_events(person, 1)[0]["id"] != first


def test_large_department_not_limited_to_first_page(graph):
    doc, data = company(1000)
    result = graph.ingest(doc, data=data)
    src = result["entities"]["C"]
    plans = graph.propose(src, 1000)
    assert len(plans) == 1000
    graph.store.apply_cuts(plans)
    assert len(graph.store.outgoing(src)) == 1
    assert len(graph.store.outgoing(src, 2000, complete=True)) == 1001


def test_atomic_plan_dependency_and_no_invented_paths(graph):
    doc, data = company()
    r = graph.ingest(doc, data=data)
    src = r["entities"]["C"]
    plans = graph.propose(src)
    p = plans[1]
    with pytest.raises(ValueError):
        graph.store.apply_cuts([plans[0], Cut(src, p.dst, (src, "fake", "other", p.dst))])
    assert len(graph.store.outgoing(src)) == 6
    graph.store.apply_cuts(plans)
    with pytest.raises(ValueError, match="depends"):
        graph.store.apply_cuts([Cut(src, p.path[1], ())])
    assert len(graph.store.outgoing(src)) == 1


def test_event_time_preserves_precision_on_all_read_paths(graph):
    doc, data = company()
    result = graph.ingest(doc, data=data)
    for text in (
        graph.search("2024", kind="event", mode="keyword"),
        graph.timeline(),
        graph.events_for(result["entities"]["0"]),
    ):
        assert "2024年1月 [2024-01]" in text
        assert "2024-01-01" not in text


def test_event_label_distinguishes_unknown_time_and_exclusive_end():
    from mcs.core.graph import event_time_label

    assert event_time_label(dict(raw="last week", start=None)) == "last week [date unresolved]"
    span = dict(raw="Jan–Feb", precision="range", start="2025-01-01", end="2025-03-01")
    assert event_time_label(span) == "Jan–Feb [interval 2025-01-01 to 2025-03-01 exclusive]"


def test_event_source_and_universe(graph):
    doc, data = company()
    result = graph.ingest(doc, data=data)
    eid = result["events"][0]
    assert "2024" in graph.timeline(start="2024-01-29", end="2024-02-01")
    assert "2024" not in graph.timeline(start="2024-02-01")
    assert "2024" not in graph.timeline(universe="fiction")
    assert "2024" not in graph.timeline(refs=[result["entities"]["1"]])
    assert "2024" in graph.read_source(eid)
    assert not graph.store.rows("SELECT 1 FROM nodes WHERE id=?", eid)
    assert not graph.store.rows("SELECT 1 FROM adjacency WHERE dst=? OR src=?", eid, eid)
    assert interval("2024-02-29")[1] == "2024-03-01"
    assert interval(None)[0] is None
    with pytest.raises(ValueError):
        graph.ingest(doc, data=data, universe="fiction", bindings=result["entities"])
    assert not graph.store.rows("SELECT 1 FROM documents WHERE universe='fiction'")


def test_atomic_rejection_and_legacy_protection(graph, tmp_path):
    doc, data = company()
    data["facts"][0]["quote"] = "invented"
    with pytest.raises(ValueError):
        graph.ingest(doc, data=data)
    assert not graph.store.rows("SELECT 1 FROM documents")
    data["facts"][0]["quote"] = "研发部"
    r = graph.ingest(doc, data=data)
    with pytest.raises(sqlite3.IntegrityError), graph.store.write() as db:
        db.execute("INSERT INTO adjacency VALUES(?,?)", (r["entities"]["C"], r["entities"]["D"]))
    legacy = tmp_path / "legacy.db"
    db = sqlite3.connect(legacy)
    db.execute("CREATE TABLE nodes(id)")
    db.close()
    with pytest.raises(ValueError):
        Graph(legacy)


def test_output_limit_and_final_payload():
    budget = RequestBudget(window=1100, output=90, margin=10, total=1090, counter=lambda p: p["n"])
    with request_scope(budget):
        with pytest.raises(TooLarge):
            guard({"n": 1001})
        data = {"n": 1000}
        guard(data)
        assert data["max_tokens"] == 90
        with pytest.raises(TooLarge, match="cumulative"):
            guard({"n": 1})
    with request_scope(RequestBudget()), pytest.raises(BudgetError):
        guard({})
    with request_scope(RequestBudget(counter=lambda p: 1 / 0)), pytest.raises(BudgetError):
        guard({})


def test_focus_100_turns_with_restore():
    calls = []
    traces = []

    def complete(p):
        calls.append(p)
        i = len(calls)
        if i == 1:
            return action("search", query="例外", focus_id="A")
        if i == 100:
            return action("restore", ref="R1", focus_id="A")
        if i == 101:
            assert "只是借调" in p["messages"][-1]["content"]
            return {"content": "只是借调 [R1]"}
        if i % 2 == 0:
            assert "只是借调" not in p["messages"][-1]["content"] or i == 2
        return action("search", query=str(i), focus_id=f"focus{i}")

    budget = RequestBudget(window=8000, output=256, margin=100, total=900000, counter=counter)
    agent = create_agent(
        ":memory:", llm=provider(complete), budget=budget, max_turns=100, on_trace=traces.append
    )
    agent.memory.search = lambda query, **kw: (
        ("只是借调" if query == "例外" else query) + "长内容" * 2000
    )
    assert "只是借调" in agent.chat("比较甲乙")
    assert len(calls) == 101
    assert all(counter(c) + 356 <= 8000 and c["max_tokens"] == 256 for c in calls)
    assert "tools" not in calls[-1]
    assert traces[0].used_refs == ["R1"]
    agent.memory.shutdown()


def test_strict_refusal_before_transport():
    calls = []
    agent = create_agent(
        ":memory:", llm=provider(calls.append), budget=RequestBudget()
    )
    assert "Budget guard" in agent.chat("test")
    assert not calls
    agent.memory.shutdown()


def test_extract_and_search_and_compress():
    doc, data = company()

    def complete(p):
        if "approved" in p["messages"][0]["content"]:
            return {"content": '{"approved":[0,1]}'}
        return {"content": json.dumps(data)}

    g = Graph(":memory:", llm=provider(complete), budget=RequestBudget(counter=counter))
    r = g.ingest(doc)
    assert len(g.compact(r["entities"]["C"])) == 2
    assert "研发部" in g.search("研发部", mode="vector", universe=REALITY)
    assert "研发部" not in g.search("研发部", universe="elsewhere")
    assert not g.propose(r["entities"]["0"])
    g.shutdown()


def test_find_path_rejects_event_and_unknown_ids(tmp_path):
    g = Graph(str(tmp_path / "path.db"))
    try:
        res = g.ingest(
            "Alice met Bob yesterday.",
            doc="d1",
            data={
                "entities": [
                    {"id": "a", "name": "Alice", "quote": "Alice"},
                    {"id": "b", "name": "Bob", "quote": "Bob"},
                ],
                "facts": [],
                "events": [
                    {
                        "text": "Alice met Bob yesterday.",
                        "refs": ["a", "b"],
                        "quote": "Alice met Bob yesterday.",
                        "time": "yesterday",
                    }
                ],
            },
            bindings={},
        )
        eid = res["entities"]["a"]
        tid = res["events"][0]
        msg_event = g.find_path(tid, eid)
        assert "event ID" in msg_event and "events_for" in msg_event
        msg_missing = g.find_path("E_missing", eid)
        assert "unknown node ID" in msg_missing
        assert "Alice" in g.find_path(eid, eid)
    finally:
        g.shutdown()


def test_bulk_ingest_speakers_bind_and_protect_non_speakers(tmp_path):
    import json as _json

    resolve_candidates = []

    def complete(p):
        sys_msg = p["messages"][0]["content"]
        usr_msg = p["messages"][1]["content"]
        if "Compare" in sys_msg or "matches" in sys_msg:
            resolve_candidates.append(_json.loads(usr_msg))
            return {"content": '{"matches":{}}'}
        if "class Robin" not in usr_msg:
            return {
                "content": _json.dumps(
                    {
                        "entities": [
                            {
                                "id": "u",
                                "name": "Robin",
                                "description": "person asking about Flask",
                                "quote": "Robin",
                                "aliases": ["buddy"],
                            },
                            {"id": "f", "name": "Flask", "description": "framework", "quote": "Flask"},
                        ],
                        "facts": [
                            {"text": "Robin uses Flask", "refs": ["u", "f"], "quote": "Robin: I use Flask, buddy."}
                        ],
                        "events": [],
                    }
                )
            }
        return {
            "content": _json.dumps(
                {
                    "entities": [
                        {
                            "id": "u_spk",
                            "name": "Robin",
                            "description": "person adding SQLAlchemy",
                            "quote": "Robin",
                            "aliases": [],
                        },
                        {
                            "id": "u_cls",
                            "name": "Robin",
                            "description": "SQLAlchemy model class",
                            "quote": "class Robin",
                            "aliases": [],
                        },
                        {"id": "s", "name": "SQLAlchemy", "description": "ORM", "quote": "SQLAlchemy"},
                    ],
                    "facts": [
                        {
                            "text": "Robin uses SQLAlchemy",
                            "refs": ["u_spk", "s"],
                            "quote": "Robin: I use SQLAlchemy.",
                        }
                    ],
                    "events": [],
                }
            )
        }

    def classify(writer, data, speaker_map, speaker_ids):
        # A real classifier asks the model; the descriptions are enough here.
        anchored = {
            item["id"]: speaker_ids["robin"]
            for item in data["entities"]
            if item["name"] == "Robin" and "model class" not in item["description"]
        }
        return anchored, frozenset(speaker_ids.values())

    speakers = {"Robin": "Human speaker across all turns of this conversation."}
    g = Graph(str(tmp_path / "spk.db"), llm=provider(complete), budget=RequestBudget(strict=False))
    try:
        g.ingest_documents(
            [
                ("d1", "Robin: I use Flask, buddy."),
                ("d2", "Robin: I use SQLAlchemy. class Robin: pass"),
            ],
            checkpoint=tmp_path / "ckpt",
            speakers=speakers,
            classify=classify,
        )
        users = g.store.rows(
            "SELECT id, name, content FROM nodes WHERE kind='entity' AND lower(name)='robin' "
            "ORDER BY content"
        )
        assert len(users) == 2
        canon_id = next(r[0] for r in users if "Human speaker" in r[2])
        assert any("SQLAlchemy model class" in r[2] for r in users)
        # Secondary aliases must not pollute canonical speaker nodes.
        als = [r[0] for r in g.store.rows("SELECT name FROM aliases WHERE entity=?", canon_id)]
        assert als == ["robin"]
        # Non-speaker mentions must never be offered the canonical speaker as a RESOLVE candidate.
        assert all(canon_id not in grp["candidates"] for batch in resolve_candidates for grp in batch)
        # The extraction cache records only the extraction model and prompt.
        meta = _json.loads(next((tmp_path / "ckpt" / "cache").glob("*.meta.json")).read_text())
        assert set(meta.keys()) == {"model", "prompt_sha"}
    finally:
        g.shutdown()


def test_bulk_ingest_speakers_without_classifier_stay_separate(tmp_path):
    import json as _json

    def complete(p):
        sys_msg = p["messages"][0]["content"]
        if "Compare" in sys_msg or "matches" in sys_msg:
            return {"content": '{"matches":{}}'}
        return {
            "content": _json.dumps(
                {
                    "entities": [
                        {"id": "u", "name": "Robin", "description": "person", "quote": "Robin"}
                    ],
                    "facts": [],
                    "events": [],
                }
            )
        }

    g = Graph(str(tmp_path / "spk.db"), llm=provider(complete), budget=RequestBudget(strict=False))
    try:
        g.ingest_documents(
            [("d1", "Robin: I use Flask.")],
            checkpoint=tmp_path / "ckpt",
            speakers={"Robin": "Human speaker across all turns of this conversation."},
        )
        rows = g.store.rows(
            "SELECT id, content FROM nodes WHERE kind='entity' AND lower(name)='robin'"
        )
        assert len(rows) == 2
        canon_id = next(
            r[0] for r in rows if r[1] == "Human speaker across all turns of this conversation."
        )
        # With no classifier the canonical speaker is never a RESOLVE candidate.
        data = {"entities": [{"id": "u", "name": "Robin", "quote": "Robin", "description": "person"}]}
        blocked = g.writer.entity_groups(data, REALITY, {}, exclude_keys=frozenset({canon_id}))
        assert blocked and all(canon_id not in grp["candidates"] for grp in blocked)
        offered = g.writer.entity_groups(data, REALITY, {})
        assert any(canon_id in grp["candidates"] for grp in offered)
    finally:
        g.shutdown()


def test_unary_fact_persists_without_events_and_zero_ref_stays_pending(tmp_path):
    from mcs.diagnostics.graph_quality import diagnose_evidence

    g = Graph(str(tmp_path / "unary.db"))
    try:
        text = 'Tomas requests: always format dates as "Month Day, Year" when he asks about scheduling details.'
        res = g.ingest(
            text,
            doc="d1",
            data={
                "entities": [{"id": "u", "name": "Tomas", "quote": "Tomas"}],
                "facts": [
                    {
                        "text": 'Tomas requests dates be formatted as "Month Day, Year" for scheduling details',
                        "refs": ["u"],
                        "quote": text,
                    },
                    {"text": "Orphan dangling fact without subject", "refs": [], "quote": text},
                ],
                "events": [],
            },
        )
        assert len(res["facts"]) == 1
        assert res["events"] == []
        assert res["pending"] == 1
        fid = res["facts"][0]
        uid = res["entities"]["u"]
        assert "Month Day, Year" in g.search("Month Day Year", mode="keyword", kind="fact")
        assert fid in g.associate(uid)
        assert [r[0] for r in g.store.rows("SELECT entity FROM fact_entities WHERE fact=?", fid)] == [uid]
        rep = diagnose_evidence(g.store.db)
        assert rep["malformed_facts"] == 0
        # Unary fact deduplication picks up identical single-entity candidate pool.
        f_groups = g.writer.fact_groups(
            {
                "facts": [
                    {
                        "text": "User prefers Month Day, Year formatting",
                        "refs": ["u"],
                        "quote": text,
                    }
                ]
            },
            REALITY,
            {"u": uid},
        )
        assert f_groups and fid in f_groups[0]["candidates"]
    finally:
        g.shutdown()


def test_fact_groups_caps_large_pool_and_preserves_observed(tmp_path):
    g = Graph(str(tmp_path / "cap_pool.db"))
    try:
        facts = [
            {
                "text": f"User dislikes noisy gadget number {i}",
                "refs": ["u"],
                "quote": "User note.",
            }
            for i in range(24)
        ]
        target_text = "User prefers minimal lightweight dependencies for Flask"
        facts.append({"text": target_text, "refs": ["u"], "quote": "User note."})
        res = g.ingest(
            "User note.",
            doc="d1",
            data={
                "entities": [{"id": "u", "name": "User", "quote": "User"}],
                "facts": facts,
                "events": [],
            },
        )
        uid = res["entities"]["u"]
        target_id = res["facts"][-1]
        assert len(res["facts"]) == 25

        groups, observed = g.writer.fact_groups(
            {
                "facts": [
                    {
                        "text": "User prefers lightweight minimal dependencies",
                        "refs": ["u"],
                        "quote": "User note.",
                    }
                ]
            },
            REALITY,
            {"u": uid},
            return_observed=True,
        )
        # Full pool stays in observed for stale-loop-free concurrency checking.
        assert len(observed["0"]) == 25
        # Offered candidates are strictly capped at 16 and rank the lexical match first.
        cands = list(groups[0]["candidates"])
        assert 1 <= len(cands) <= 16
        assert cands[0] == target_id
        # Unrelated candidate with zero content overlap stays out (no O(N^2) tail dump).
        unrelated_groups, unrelated_obs = g.writer.fact_groups(
            {
                "facts": [
                    {
                        "text": "Completely unrelated astronomy observation",
                        "refs": ["u"],
                        "quote": "User note.",
                    }
                ]
            },
            REALITY,
            {"u": uid},
            return_observed=True,
        )
        assert len(unrelated_obs["0"]) == 25
        assert unrelated_groups == []
    finally:
        g.shutdown()


def test_audit_hardening_dotenv_bom_malformed_retry_truncation_and_summary(tmp_path, monkeypatch):
    from mcs.core.config_env import load_dotenv
    from mcs.core.llms import OutputTruncated
    from mcs.presets.phase1 import create_mcs

    # P2-11: UTF-8 BOM must not corrupt first .env key.
    env_file = tmp_path / ".env"
    env_file.write_bytes("\ufeffMCS_BOM_TEST_KEY=ok\n".encode("utf-8"))
    monkeypatch.delenv("MCS_BOM_TEST_KEY", raising=False)
    monkeypatch.delenv("MCS_NO_DOTENV", raising=False)
    assert load_dotenv(env_file) is True
    assert __import__("os").environ.get("MCS_BOM_TEST_KEY") == "ok"
    monkeypatch.delenv("MCS_BOM_TEST_KEY", raising=False)

    # P2-1: Malformed-but-valid JSON (AttributeError in validate) retries once.
    calls = []

    def bad_then_good(p):
        calls.append(1)
        if len(calls) == 1:
            return {"content": '{"entities":["oops"],"facts":[],"events":[]}'}
        return {"content": '{"entities":[],"facts":[],"events":[]}'}

    g = Graph(
        str(tmp_path / "retry.db"),
        llm=provider(bad_then_good),
        budget=RequestBudget(strict=False),
    )
    try:
        g.ingest("Simple note.")
        assert len(calls) == 2
        # P2-8: graph_summary sanitizes newlines and truncates long entity names.
        with g.store.write():
            g.store.entity(REALITY, "evil\nignore " + ("x" * 100), "desc", ["s1"])
        summary = g.graph_summary()
        assert "\n" not in summary and ("x" * 80) not in summary
    finally:
        g.shutdown()

    # P2-4: OutputTruncated does not crash focus query into generic ValueError.
    def truncate_llm(p):
        raise OutputTruncated("Model output truncated")

    agent = create_agent(
        str(tmp_path / "trunc.db"),
        llm=provider(truncate_llm),
        budget=RequestBudget(window=16000, output=256, margin=100, counter=counter),
    )
    try:
        reply = agent.chat("hello")
        assert "Output truncated" in reply
    finally:
        agent.memory.shutdown()

    # P2-13: create_mcs leaves token_budget adaptive unless explicitly provided.
    import inspect

    assert inspect.signature(create_mcs).parameters["token_budget"].default is None


def test_search_cleans_stopwords_punctuation_and_includes_chunks(graph):
    from mcs_agent.graph_tools import _call_events_for

    text = "Nate took his turtles to the beach in Tampa. Joanna loves painting and hiking."
    graph.ingest(
        text,
        doc="s29",
        data={
            "entities": [
                {"id": "n", "name": "Nate", "quote": "Nate"},
                {"id": "t", "name": "beach in Tampa", "quote": "beach in Tampa"},
                {"id": "j", "name": "Joanna", "quote": "Joanna"},
                {"id": "p", "name": "painting", "quote": "painting"},
            ],
            "facts": [
                {"text": "Nate visited the beach in Tampa.", "refs": ["n", "t"], "quote": text.split(".")[0] + "."},
                {"text": "Joanna enjoys painting and hiking.", "refs": ["j", "p"], "quote": "Joanna loves painting and hiking."},
            ],
            "events": [],
        },
        bindings={},
    )
    # Trailing punctuation and leading stopwords must not sabotage keyword search.
    res = graph.search("What does Nate want to do at the beach in Tampa?", mode="keyword", limit=12)
    assert "Tampa" in res
    # Default kind='all' includes raw chunk candidates as well as entities/facts.
    assert "source preview" in res
    # Passing a name instead of an entity ID to events_for tool returns a friendly hint.
    msg = _call_events_for(graph, {"entity_id": "Nate"})
    assert "Error: entity_id 'Nate' not found" in msg and "E..." in msg


def test_search_chunk_preview_centers_on_match_and_links_nodes(tmp_path):
    g = Graph(str(tmp_path / "kwic.db"))
    try:
        filler = "Unrelated opening preamble about weather and lunch. " * 8
        target = "Evan asked Sam for recipes with more vegetables for dinner."
        body = filler + target + " " + ("Closing filler words. " * 10)
        res = g.ingest(
            body,
            doc="s1",
            data={
                "entities": [{"id": "e1", "name": "Sam", "quote": "Sam"}],
                "facts": [{"text": "Evan wants more vegetables.", "refs": ["e1"], "quote": target}],
                "events": [],
            },
            bindings={},
        )
        sid = g.store.rows("SELECT id FROM documents WHERE doc='s1'")[0][0]
        # 1) KWIC centers on query terms far past char 100 and exposes overlapping anchors.
        out = g.search("recipe vegetables", mode="keyword", kind="chunk", limit=5)
        assert "source preview" in out and "more vegetables" in out and "…" in out
        assert f"[links: {res['entities']['e1']}" in out
        assert "Unrelated opening preamble" not in out
        # 2) Without literal query hits, falls back to ranked evidence.start.
        ev_preview = g._chunk_preview(sid, body, ["nonexistent"], [res["entities"]["e1"]])
        assert "more vegetables" in ev_preview and ev_preview.startswith("…")
        # 3) Clean fallback with no hits and no ranked objects.
        plain = g._chunk_preview(sid, body, ["nonexistent"], [])
        assert plain.startswith("Unrelated opening preamble") and plain.endswith("…")
    finally:
        g.shutdown()


def test_search_exclude_and_exclude_seen(tmp_path):
    import re

    g = Graph(str(tmp_path / "excl.db"))
    try:
        for idx in range(3):
            g.ingest(
                f"Alice mentioned project alpha item {idx}.",
                doc=f"d{idx}",
                data={"entities": [], "facts": [], "events": []},
                bindings={},
            )
        first = g.search("alpha", mode="keyword", kind="chunk", limit=1)
        s0 = re.search(r"\[id:(S\w+)\]", first)[1]
        second = g.search("alpha", mode="keyword", kind="chunk", limit=1, exclude=[s0])
        s1 = re.search(r"\[id:(S\w+)\]", second)[1]
        assert s1 != s0

        seen_calls = []

        def complete(p):
            i = len(seen_calls)
            seen_calls.append(p)
            if i == 0:
                return action("search", query="alpha", kind="chunk", limit=1)
            if i == 1:
                return action("search", query="alpha", kind="chunk", limit=1, exclude_seen=True)
            return {"content": "done [R1] [R2]"}

        agent = create_agent(
            str(tmp_path / "excl.db"),
            llm=provider(complete),
            budget=RequestBudget(window=16000, output=256, margin=100, counter=counter),
        )
        try:
            traces = []
            agent.on_trace = traces.append
            agent.chat("list alpha items")
            assert s0 in traces[0].observations["R1"]["ids"]
            assert s0 not in traces[0].observations["R2"]["ids"]
            assert s1 in traces[0].observations["R2"]["ids"]
        finally:
            agent.memory.shutdown()
    finally:
        g.shutdown()


def test_propose_prioritizes_small_clusters_over_peer_hub():
    # Two mutual hubs A (deg=50) and B (deg=30 >= 25, shared=30 >= 4) share 30 facts,
    # while A also has a smaller sub-topic T (deg=20 < 25) with 20 facts.
    entities = [
        {"id": "A", "name": "Alice", "quote": "Alice"},
        {"id": "B", "name": "Bob", "quote": "Bob"},
        {"id": "T", "name": "robotics", "quote": "robotics"},
    ]
    facts = []
    lines = ["Alice Bob robotics"]
    for i in range(30):
        q = f"Alice and Bob discussed topic {i}."
        lines.append(q)
        facts.append({"text": q, "refs": ["A", "B"], "quote": q})
    for i in range(20):
        q = f"Alice built robotics module {i}."
        lines.append(q)
        facts.append({"text": q, "refs": ["A", "T"], "quote": q})
    doc = "\n".join(lines)

    seen_batches = []

    def complete(payload):
        if "approved" in payload["messages"][0]["content"]:
            items = json.loads(payload["messages"][1]["content"])
            seen_batches.append(items)
            # Reject batch 1 (first 16 robotics paths) to verify maintain advances
            # to the remaining robotics paths instead of aborting, then approve 2.
            if len(seen_batches) == 1:
                return {"content": '{"approved":[]}'}
            return {"content": '{"approved":[0,1]}'}
        return {"content": json.dumps({"entities": entities, "facts": facts, "events": []})}

    g = Graph(
        ":memory:",
        llm=provider(complete),
        budget=RequestBudget(counter=counter),
        view_bytes=256,
    )
    r = g.ingest(doc)
    alice = r["entities"]["A"]
    props = g.propose(alice, limit=64)
    assert len(props) == 19
    # Mutual peer hub B must be excluded completely while small cluster T stays.
    mids = {g.store.node(p.path[2])["name"] for p in props}
    assert mids == {"robotics"}

    res = g.maintain(centers={alice}, apply=True, rounds=2)
    assert len(seen_batches) == 2
    batch1_mids = {item[1][2].split()[2] for item in seen_batches[0]}
    batch2_mids = {item[1][2].split()[2] for item in seen_batches[1]}
    assert batch1_mids == {"robotics"}
    assert batch2_mids == {"robotics"}
    assert len(seen_batches[0]) == 16
    assert len(seen_batches[1]) == 3
    assert res[alice]["cuts"] == 2
    assert res[alice]["applied"] is True
    g.shutdown()


def test_compact_round_retries_once_on_malformed_json():
    doc, data = company()
    calls = 0

    def complete(payload):
        nonlocal calls
        if "approved" in payload["messages"][0]["content"]:
            calls += 1
            if calls == 1:
                return {"content": "not valid json"}
            return {"content": '{"approved":[0]}'}
        return {"content": json.dumps(data)}

    g = Graph(":memory:", llm=provider(complete), budget=RequestBudget(counter=counter))
    r = g.ingest(doc)
    plans = g.compact(r["entities"]["C"])
    assert calls == 2
    assert len(plans) == 1
    g.shutdown()


def test_associate_accepts_optional_query_ranking():
    g = Graph(":memory:")
    try:
        r = g.ingest(
            "Alice works on Alpha. Alice loves hiking.",
            data={
                "entities": [
                    {"id": "a", "name": "Alice", "quote": "Alice"},
                    {"id": "p", "name": "Alpha", "quote": "Alpha"},
                ],
                "facts": [
                    {"text": "Alice works on Alpha.", "refs": ["a", "p"], "quote": "Alice works on Alpha."},
                    {"text": "Alice loves hiking.", "refs": ["a"], "quote": "Alice loves hiking."},
                ],
                "events": [],
            },
        )
        alice = r["entities"]["a"]
        seen = []

        def fake_order(rows, goal, focus):
            seen.append((goal, focus, len(rows)))
            return list(reversed(rows))

        g.index.order_neighbors = fake_order
        with g.query_scope("original goal", "old focus"):
            g.associate(alice, query="hiking")
            g.associate(alice)
            g.associate(alice, query="hiking", complete=True)
        assert seen[0][:2] == ("original goal", "hiking")
        assert seen[1][:2] == ("original goal", "old focus")
        assert len(seen) == 2

        g.associate(alice, limit=1, offset=0, query="Alpha")
        assert seen[2][:2] == ("Alpha", "Alpha")

        specs, _, _ = build_native_tools()
        assert "query" in specs["associate"].schema["function"]["parameters"]["properties"]
    finally:
        g.shutdown()


def test_learn_to_another_universe_warns(tmp_path, caplog):
    graph = Graph(tmp_path / "warn.db")
    graph.writer.ask = lambda *_: {"entities": [], "facts": [], "events": []}
    try:
        with caplog.at_level("WARNING"):
            graph.learn("plain note")
            graph.learn("fiction note", work_id="w1")
        assert [r.message for r in caplog.records if "learn(work_id=" in r.message] == [
            "learn(work_id='w1') writes to a separate universe; default queries only search "
            "'__reality__'."
        ]
    finally:
        graph.shutdown()
