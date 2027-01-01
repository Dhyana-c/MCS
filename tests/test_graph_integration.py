"""Transport-independent ingestion, cost and replay checks."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mcs import Graph, RequestBudget
from mcs.core import activation
from mcs.stores.graph_store import REALITY
from mcs_agent import create_agent
from mcs_agent.llms import AnthropicAgentLLM
from tests.graph_helpers import action, company, counter, provider


@pytest.fixture
def graph(tmp_path):
    g = Graph(tmp_path / "test.db")
    yield g
    g.shutdown()


def test_reopen_supplement_and_cost(tmp_path):
    doc, data = company()
    bare = {
        "entities": [x for x in data["entities"] if x["id"] != "D"],
        "facts": [x for x in data["facts"] if "D" not in x["refs"]],
        "events": [],
    }
    path = tmp_path / "graph.db"
    g = Graph(path)
    ids = g.ingest(doc, doc="example", data=bare)
    c = ids["entities"]["C"]
    assert not g.propose(c)
    g.shutdown()

    def respond(p):
        prompt = p["messages"][0]["content"]
        assert "Extract only missing" in prompt
        extra = json.loads(json.dumps(data))
        extra["events"] = []
        for item in extra["entities"]:
            item["id"] = ids["entities"].get(item["id"], item["id"])
        for f in extra["facts"]:
            f["refs"] = [ids["entities"].get(k, k) for k in f["refs"]]
        return {"content": json.dumps(extra)}

    g = Graph(path, llm=provider(respond), budget=RequestBudget(counter=counter))
    g.supplement(ids["source"])
    assert len(g.propose(c)) == 5
    assert len(g.store.rows("SELECT * FROM documents")) == 1
    assert len(g.store.rows("SELECT * FROM nodes WHERE kind='entity'")) == 7
    assert len(g.writer.metrics) == 1
    g.store.apply_cuts(g.propose(c))
    g.shutdown()
    g = Graph(path)
    assert len(g.store.outgoing(c)) == 1
    assert g.store.undo(c) == 5
    g.shutdown()


def test_alias_match_requires_semantic_approval(graph):
    doc, data = company(2)
    # Candidate IDs are random. Give the mock resolver an unambiguous source quote.
    employee = next(e for e in data["entities"] if e["id"] == "0")
    employee["quote"] = "员工0属于公司甲"
    ids = graph.ingest(doc, data=data)
    new = {"entities": [{"id": "x", "name": "员工0", "quote": "员工0"}], "facts": [], "events": []}
    graph.writer.llm = provider(lambda p: {"content": '{"matches":{"x":"nonexistent"}}'})
    graph.budget = graph.writer.budget = RequestBudget(counter=counter)
    other = graph.ingest("另一位员工0", data=new)
    assert other["entities"]["x"] != ids["entities"]["0"]
    assert "ambiguous name:" in graph.search("员工0", mode="keyword")
    assert ids["entities"]["0"] in graph.timeline()
    assert other["entities"]["x"] not in graph.timeline()

    def approve(p):
        group = json.loads(p["messages"][-1]["content"])[0]
        assert all(k.startswith("k") for k in group["candidates"])
        assert len(group["candidates"]) == 2
        (key,) = [k for k, v in group["candidates"].items() if v[2] == "员工0属于公司甲"]
        return {"content": json.dumps({"matches": {"x": key}})}

    graph.writer.llm = provider(approve)
    third = graph.ingest("公司甲的员工0", data=new)
    assert third["entities"]["x"] == ids["entities"]["0"]


def test_calendar_range_and_paging(graph):
    doc, data = company()
    data["events"][0]["through"] = "2024-06"
    doc = doc.replace("2024年1月", "2024年1月至6月")
    event = data["events"][0]
    event.update(time="2024年1月至6月", quote=doc.split("。")[-1], text=doc.split("。")[-1])
    r = graph.ingest(doc, data=data)
    assert "2024" in graph.timeline(start="2024-06-30")
    assert "2024" not in graph.timeline(start="2024-07-01")
    assert "next offset=1" in graph.associate(r["entities"]["C"], limit=1)


def test_failed_embeddings_do_not_rollback_graph(tmp_path):
    class Down:
        fingerprint = "offline"

        def encode(self, texts):
            raise TimeoutError

    g = Graph(tmp_path / "test.db", embedding=Down())
    doc, data = company()
    g.ingest(doc, data=data)
    assert "研发部" in g.search("研发部", mode="vector")
    assert len(g.store.rows("SELECT obj FROM vector_jobs")) == 20
    g.shutdown()


def test_vector_model_version_and_namespace(tmp_path):
    np = pytest.importorskip("numpy")

    class Encoder:
        dim = 2
        fingerprint = "demo1"

        def encode(self, texts):
            return np.array(
                [[1, 0] if "研发部" in s or s == "R&D" else [0, 1] for s in texts], dtype="<f4"
            )

    g = Graph(tmp_path / "test.db", embedding=Encoder())
    doc, data = company()
    g.ingest(doc, data=data)
    assert "研发部" in g.search("R&D", kind="entity", mode="vector", limit=1)
    key = (REALITY, "entity", "demo1")
    cached = g.index.cache[key]
    activation.reinforce(g.store, [cached[0][0]])
    g.search("R&D", kind="entity", mode="vector", limit=1)
    assert g.index.cache[key] is cached
    with g.store.write() as db:
        db.execute("UPDATE vectors SET hop=NULL WHERE obj=?", (cached[0][0],))
    g.search("R&D", kind="entity", mode="vector", limit=1)
    assert g.index.cache[key] is not cached
    assert "研发部" not in g.search("R&D", kind="entity", universe="fiction", mode="vector")
    g.index.encoder.fingerprint = "demo2"
    assert "研发部" not in g.search("R&D", kind="entity", mode="vector")
    assert not g.ingest_documents([], checkpoint=tmp_path / "jobs")["index_ready"]
    g.index.rebuild()
    assert g.index.refresh(2) == 20
    assert g.ingest_documents([], checkpoint=tmp_path / "jobs")["index_ready"]
    assert "研发部" in g.search("R&D", kind="entity", mode="vector", limit=1)
    g.shutdown()


def test_anthropic_budget_after_conversion():
    llm = AnthropicAgentLLM(model="test", api_key="")
    bodies = []

    def create(**p):
        bodies.append(p)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="答复")], usage=None)

    llm._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    counted = []

    def count(p):
        counted.append(p.copy())
        return 900

    agent = create_agent(
        ":memory:",
        llm=llm,
        budget=RequestBudget(window=1200, margin=100, output=200, counter=count),
    )
    assert agent.chat("test") == "答复"
    assert bodies == counted and bodies[0]["max_tokens"] == 200
    assert "system" in bodies[0] and "input_schema" in bodies[0]["tools"][0]
    agent.memory.shutdown()


def test_real_loop_rejects_overflow_and_unknown_citations():
    requests = []

    def respond(payload):
        requests.append(payload)
        if len(requests) == 1:
            return action("search", query="甲", focus_id="alpha")
        return {"content": "结果 [R1] [R999]"}

    traces = []
    agent = create_agent(
        ":memory:",
        llm=provider(respond),
        budget=RequestBudget(counter=counter),
        on_trace=traces.append,
    )
    agent.memory.ingest(company()[0], data=company()[1])
    assert "invalid ref" in agent.chat("搜索甲")
    assert "公司甲" in traces[0].evidence["R1"]
    assert "预算守门" in agent.chat("大" * 50000)
    assert len(requests) == 2
    agent.memory.shutdown()


def test_sdk_eval_replay(tmp_path, monkeypatch, capsys):
    """Run the CLI with the real OpenAI serializer and an in-process mock transport."""
    import httpx
    import openai

    from mcs_agent.__main__ import main
    from mcs_agent.llms import OpenAIAgentLLM

    raw, data = company()
    sample = tmp_path / "eval.jsonl"
    sample.write_text(
        json.dumps(
            {
                "id": "company",
                "text": raw,
                "question": "员工0在哪里工作？",
                "expect": ["研发部"],
                "evidence": ["员工0"],
            }
        ),
        encoding="utf-8",
    )
    requests = []

    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            message = {"content": json.dumps(data, ensure_ascii=False)}
        elif len(requests) == 2:
            message = action("search", query="员工0", mode="keyword", focus_id="任职")
            message["reasoning_content"] = "PRIVATE_SENTINEL"
        else:
            assert "研发部" in payload["messages"][-1]["content"]
            message = {"content": "研发部 [R1]"}
        return httpx.Response(
            200,
            json={
                "id": "mock",
                "created": 1,
                "model": "mock",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", **message},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 40,
                    "total_tokens": 140,
                    "completion_tokens_details": {"reasoning_tokens": 22},
                },
            },
        )

    with openai.OpenAI(
        api_key="local-test",
        base_url="http://localhost/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(handle)),
    ) as client:
        monkeypatch.setattr(OpenAIAgentLLM, "_get_client", lambda self: client)
        monkeypatch.setenv("MCS_API_KEY", "local-test")
        monkeypatch.setattr(
            "sys.argv",
            [
                "mcs_agent",
                "evaluate",
                str(sample),
                "--model",
                "mock",
                "--allow-estimate",
                "--thinking",
                "disabled",
                "--db",
                str(tmp_path / "eval.db"),
            ],
        )
        main()
    result, metrics = map(json.loads, capsys.readouterr().out.splitlines())
    assert result["answer_contains_all"] and result["evidence_contains_all"]
    assert result["tokens"] == 280 and len(metrics["write_calls"]) == 1
    assert len(requests) == 3 and all(p["max_tokens"] == 4096 for p in requests)
    assert all(r["thinking"] == {"type": "disabled"} for r in requests)
    assert "PRIVATE_SENTINEL" not in json.dumps(requests)
    assert metrics["task_tokens"] == 420
    assert result["rounds"][0] == {"input": 100, "output": 40, "reasoning": 22, "visible": 18}


def test_misquoted_source_retry_once():
    text, data = company()
    calls = []

    def respond(payload):
        calls.append(payload)
        obj = json.loads(json.dumps(data))
        if len(calls) == 1:
            obj["facts"][0]["quote"] = "paraphrase"
        return {"content": json.dumps(obj)}

    g = Graph(":memory:", llm=provider(respond), budget=RequestBudget(counter=counter))
    result = g.ingest(text)
    assert len(calls) == 2 and len(result["facts"]) == 11
    assert "paraphrase" not in g.read_source(result["facts"][0])
    g.shutdown()


def test_parallel_refs_survive_small_projection():
    from mcs_agent.focus import QueryState, Record

    state = QueryState()
    for i in range(3):
        ref = f"R{i + 1}"
        state.recent.append(ref)
        state.records[ref] = Record(str(i), "search", f"[id:S{i}] " + "原文" * 4000)
    projection = json.loads(state.project(256))
    assert [r[0] for r in projection["latest_refs"]] == state.recent
    for i, (_, scope, preview) in enumerate(projection["latest_refs"]):
        assert scope == str(i)
        assert f"[id:S{i}]" in preview
    assert "原文" in state.restore({"ref": "R1", "offset": 7000})


def test_chunk_multi_term_ranks_and_preserves_full_source(graph):
    data = {"entities": [], "facts": [], "events": []}
    graph.ingest("其他档案 核验编号", doc="other", data=data)
    source = graph.ingest("档案甲" + "正文" * 200 + "核验编号123", doc="example", data=data)[
        "source"
    ]
    preview = graph.search("档案甲 核验编号", kind="chunk", mode="keyword", limit=1)
    assert source in preview and "123" not in preview.split("preview")[-1]
    assert "核验编号123" in graph.read_source(source)


def test_repeated_document_projection_preserves_archive_and_events():
    from mcs_agent.focus import QueryState, Record

    raw = "[id:S1] 原文。" + "设备例行巡检正常。" * 100 + "例外已撤销。"
    state = QueryState()
    state.records["R1"] = Record("main", 'read_source {"node_id": "S1"}', raw)
    preview = state.records["R1"].preview()
    assert "repeated 100x consecutively" in preview and "例外已撤销" in preview
    assert state.restore({"ref": "R1"}).endswith(raw)
    assert Record("main", "events_for {}", raw).preview() == raw
    assert Record("main", 'read_source {"node_id": "T1"}', raw).preview() == raw


def test_repeated_batches_offer_restore_before_forcing_answer():
    calls = []

    def respond(p):
        calls.append(p)
        if len(calls) <= 3:
            assert len(p["tools"]) > 1
            batch = action("search", query="甲")
            batch["tool_calls"].extend(action("search", query="乙")["tool_calls"])
            return batch
        if len(calls) == 4:
            assert [s["function"]["name"] for s in p["tools"]] == ["read_source"]
            return action("read_source", ref="R1")
        assert "甲的证据" in p["messages"][-1]["content"]
        return {"content": "已复核 [R1]"}

    agent = create_agent(":memory:", llm=provider(respond), budget=RequestBudget(counter=counter))
    agent.memory.search = lambda query, **kw: query + "的证据"
    try:
        assert agent.chat("核实") == "已复核 [R1]"
    finally:
        agent.memory.shutdown()


def test_one_hop_lifecycle_and_direction(tmp_path):
    np = pytest.importorskip("numpy")

    class Encoder:
        dim = 2
        fingerprint = "one-hop"

        def encode(self, texts):
            return np.array(
                [[1, 0] if "员工0属于公司甲" in s or s == "query" else [0, 1] for s in texts],
                dtype="<f4",
            )

    path = tmp_path / "hop.db"
    g = Graph(path, embedding=Encoder())
    try:
        doc, data = company()
        result = g.ingest(doc, data=data)
        center = result["entities"]["C"]
        employee = result["entities"]["0"]
        universe = g.store.node(center)["universe"]

        def scores(contextual):
            return dict(
                g.index.candidates(["query"], universe, "entity", 50, contextual=contextual)[0]
            )

        assert scores(False)[center] == 0
        assert scores(True)[center] == pytest.approx(0.8)
        assert "2024" not in g.index.neighborhood(employee)
        assert g.store.rows("SELECT count(*) FROM vectors WHERE hop IS NOT NULL")[0][0] == 18
        assert (
            g.store.rows(
                "SELECT count(*) FROM vectors WHERE kind IN ('chunk','event') AND hop IS NOT NULL"
            )[0][0]
            == 0
        )
        other = Graph(path)
        try:
            other.store.apply_cuts(other.propose(center))
        finally:
            other.shutdown()
        assert [r[0] for r in g.store.rows("SELECT obj FROM vector_jobs")] == [center]
        assert scores(True)[center] == 0
        assert g.index.refresh() == 1
        assert scores(True)[center] == 0 and scores(True)[employee] > 0
        assert "员工0属于公司甲" not in g.associate(center)
        assert "员工0属于公司甲" in g.associate(employee)
        assert g.store.undo(center) == 5
        assert g.index.refresh() == 1 and scores(True)[center] > 0
        with g.store.write() as db:
            db.execute("UPDATE nodes SET content='新描述' WHERE id=?", (employee,))
        assert {r[0] for r in g.store.rows("SELECT obj FROM vector_jobs")} == {
            employee,
            *[r["id"] for r in g.store.outgoing(employee)],
        }
    finally:
        g.shutdown()


def test_embedding_snapshot_changed_during_request(graph):
    np = pytest.importorskip("numpy")
    doc, data = company()
    center = graph.ingest(doc, data=data)["entities"]["C"]

    class Changing:
        dim = 2
        fingerprint = "change"
        changed = False

        def encode(self, texts):
            if not self.changed and any("entity 公司甲 " in t for t in texts):
                self.changed = True
                graph.store.apply_cuts(graph.propose(center))
            return np.ones((len(texts), 2), dtype="<f4")

    graph.index.encoder = Changing()
    graph.index.refresh(1)
    assert graph.store.rows("SELECT 1 FROM vector_jobs WHERE obj=?", center)
    graph.index.refresh(5)
    assert not graph.store.rows("SELECT 1 FROM vector_jobs")
    assert "员工0属于公司甲" not in graph.index.neighborhood(center)


def test_old_index_upgrade_is_idempotent(tmp_path):
    import sqlite3

    from mcs.stores.graph_store import APP_ID, SCHEMA

    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(f"PRAGMA application_id={APP_ID}; PRAGMA user_version=1;" + SCHEMA)
    db.execute("INSERT INTO nodes VALUES('E1','u','entity','张三','描述','key')")
    db.execute("INSERT INTO vectors VALUES('E1','u','entity','old',?)", (b"1234",))
    db.commit()
    db.close()
    for _ in range(2):
        g = Graph(path)
        try:
            assert tuple(g.store.rows("SELECT vec,hop FROM vectors")[0]) == (b"1234", None)
            assert [r[0] for r in g.store.rows("SELECT obj FROM vector_jobs")] == ["E1"]
        finally:
            g.shutdown()


def test_dense_corpus_title_beats_frequent_terms(graph):
    from tests.graph_helpers import seed

    ids = seed(graph, dense=True)
    assert graph.store.rows("SELECT sum(length(body)) FROM documents")[0][0] > 250000
    for name, source in zip(("苍松", "白鹭", "紫藤"), ids, strict=True):
        result = graph.search(name + "档案 门位 核验编号", kind="chunk", limit=1)
        assert source in result


def test_auto_split_uses_reviewed_routes_and_preserves_events():
    def review(p):
        assert "approved" in p["messages"][0]["content"]
        material = json.loads(p["messages"][-1]["content"])
        return {"content": json.dumps({"approved": list(range(len(material)))})}

    graph = Graph(
        ":memory:",
        llm=provider(review),
        budget=RequestBudget(counter=counter),
        auto_split=True,
        view_bytes=550,
    )
    try:
        doc, data = company(8)
        r = graph.ingest(doc, data=data)
        assert any(m["cuts"] for m in r["maintenance"].values())
        assert len(graph.store.rows("SELECT id FROM events")) == 1
        assert len(graph.store.outgoing(r["entities"]["C"], complete=True)) == 9
    finally:
        graph.shutdown()


def test_shared_factory_native_database_preserves_complete_context(tmp_path):
    import sqlite3

    import mcs_agent
    from mcs import create_mcs

    path = tmp_path / "native.db"
    facade = create_mcs(db_path=str(path))
    try:
        sentences = ["小周是员工"] + [f"岗位{i}执行卫星通信任务{i}" for i in range(65)]
        result = facade.graph.ingest(
            "。".join(sentences),
            data={
                "entities": [
                    {"id": "person", "name": "小周", "quote": "小周"},
                    *[
                        {"id": f"t{i}", "name": f"岗位{i}", "quote": f"岗位{i}"}
                        for i in range(65)
                    ],
                ],
                "facts": [
                    {
                        "text": sentences[i + 1],
                        "quote": sentences[i + 1],
                        "refs": ["person", f"t{i}"],
                    }
                    for i in range(65)
                ],
                "events": [],
            },
        )
        person = result["entities"]["person"]
    finally:
        facade.shutdown()

    calls = []

    def respond(payload):
        calls.append(payload)
        if len(calls) == 1:
            return action("associate", seed_id=person)
        return {"content": "员工 [R1]"}

    assert create_agent is mcs_agent.create_agent
    agent = create_agent(path, llm=provider(respond), budget=RequestBudget(counter=counter))
    try:
        assert "卫星通信" in agent.memory.search("卫星", mode="keyword")
        assert agent.chat("核实岗位") == "员工 [R1]"
        text = calls[-1]["messages"][-1]["content"]
        fact_ids = set(result["facts"])
        assert sum(key in text for key in fact_ids) == 65
        assert "learn" not in agent.dispatch
        assert "events_for" in agent.dispatch
    finally:
        agent.memory.shutdown()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM nodes WHERE id=?", (person,)).fetchone()[0] == 1
        assert db.execute("SELECT name FROM sqlite_master WHERE name='adjacency'").fetchone()
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='document_chunks'").fetchone()


def test_agent_builder_opens_graph_and_web_view(tmp_path):
    from mcs_agent.builder import AgentBuilder, AgentConfig, LLMConfig

    path = tmp_path / "memory.db"
    graph = Graph(path)
    doc, data = company(2)
    center = graph.ingest(doc, data=data)["entities"]["C"]
    graph.shutdown()
    agent = AgentBuilder(
        AgentConfig(db_path=str(path), llm=LLMConfig("deepseek", "demo", "local-test"))
    ).build()
    try:
        view = agent.memory.graph_view(center)
        assert view["node"]["name"] == "公司甲"
        assert len(view["edges"]) == 3
        assert agent.memory.graph_view("__seed_root__")["nodes"]
        assert agent.memory.graph_view("nonsense") is None
        assert "events_for" in agent.dispatch
    finally:
        agent.memory.shutdown()


def test_unknown_layout_is_not_modified(tmp_path):
    import sqlite3

    path = tmp_path / "unrelated.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE other(id TEXT)")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="Unrecognized"):
        create_agent(path, model="demo")
    assert path.read_bytes() == before
