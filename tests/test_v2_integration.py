"""Transport-independent ingestion, cost and replay checks."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mcs.v2 import Graph, RequestBudget, create_agent
from mcs_agent.llms import AnthropicAgentLLM
from tests.v2_helpers import action, company, counter, provider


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
        assert "只补抽" in prompt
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
    assert "同名待区分" in graph.search("员工0", mode="keyword")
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
    assert "研发部" not in g.search("R&D", kind="entity", universe="fiction", mode="vector")
    g.index.encoder.fingerprint = "demo2"
    assert "研发部" not in g.search("R&D", kind="entity", mode="vector")
    g.index.rebuild()
    assert g.index.refresh(2) == 20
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
    assert "无效引用" in agent.chat("搜索甲")
    assert "公司甲" in traces[0].evidence["R1"]
    assert "预算保护" in agent.chat("大" * 50000)
    assert len(requests) == 2
    agent.memory.shutdown()


def test_sdk_eval_replay(tmp_path, monkeypatch, capsys):
    """Run the CLI with the real OpenAI serializer and an in-process mock transport."""
    import httpx
    import openai

    from mcs.v2.__main__ import main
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
                "mcs.v2",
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
    source = graph.ingest("档案甲" + "正文" * 100 + "核验编号123", doc="example", data=data)[
        "source"
    ]
    preview = graph.search("档案甲 核验编号", kind="chunk", mode="keyword", limit=1)
    assert source in preview and "123" not in preview.split("预览")[-1]
    assert "核验编号123" in graph.read_source(source)


def test_repeated_document_projection_preserves_archive_and_events():
    from mcs_agent.focus import QueryState, Record

    raw = "[id:S1] 原文。" + "设备例行巡检正常。" * 100 + "例外已撤销。"
    state = QueryState()
    state.records["R1"] = Record("main", 'read_source {"node_id": "S1"}', raw)
    preview = state.records["R1"].preview()
    assert "连续重复100次" in preview and "例外已撤销" in preview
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
            assert [s["function"]["name"] for s in p["tools"]] == ["restore"]
            return action("restore", ref="R1")
        assert "甲的证据" in p["messages"][-1]["content"]
        return {"content": "已复核 [R1]"}

    agent = create_agent(":memory:", llm=provider(respond), budget=RequestBudget(counter=counter))
    agent.memory.search = lambda query, **kw: query + "的证据"
    try:
        assert agent.chat("核实") == "已复核 [R1]"
    finally:
        agent.memory.shutdown()
