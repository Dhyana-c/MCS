"""FastAPI 对话后端测试（注入 fake agent，不依赖真 MCS / LLM）。"""

from __future__ import annotations

import subprocess
import sys

from fastapi.testclient import TestClient

from mcs_agent.app import create_app


class FakeAgent:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def chat(self, message: str) -> str:
        self.calls.append(message)
        return f"reply:{message}"


def test_health():
    client = TestClient(create_app(FakeAgent()))
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_chat_roundtrip():
    agent = FakeAgent()
    client = TestClient(create_app(agent))
    r = client.post("/chat", json={"message": "你好"})
    assert r.status_code == 200
    assert r.json() == {"reply": "reply:你好"}
    assert agent.calls == ["你好"]


def test_chat_empty_message_ok():
    client = TestClient(create_app(FakeAgent()))
    r = client.post("/chat", json={"message": ""})
    assert r.status_code == 200
    assert r.json()["reply"] == "reply:"


def test_chat_missing_field_rejected():
    client = TestClient(create_app(FakeAgent()))
    r = client.post("/chat", json={})
    assert r.status_code == 422  # pydantic 校验失败


def test_agent_exception_returns_500():
    class Crash:
        def chat(self, m):
            raise RuntimeError("boom")

    # 不把服务端异常重抛为测试异常，拿真实 500 响应
    client = TestClient(create_app(Crash()), raise_server_exceptions=False)
    r = client.post("/chat", json={"message": "x"})
    assert r.status_code == 500


def test_root_serves_index_html():
    client = TestClient(create_app(FakeAgent()))
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers.get("content-type", "")
    assert "MCS — Maximum-Context Subgraph" in r.text


# === /graph/expand 只读可视化端点（task 4.1 / 4.2） ===


class _FakeMemory:
    """暴露 graph_view 的 fake memory：已知 id 返回视图，ghost 返回 None。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def graph_view(self, node_id: str) -> dict | None:
        self.calls.append(node_id)
        if node_id == "ghost":
            return None
        return {
            "node": {
                "id": node_id, "name": node_id, "content": "",
                "node_class": "概念", "hub": False, "degree": 0,
            },
            "nodes": [],
            "edges": [],
        }


class _AgentWithMemory:
    def __init__(self) -> None:
        self.memory = _FakeMemory()

    def chat(self, message: str) -> str:
        return f"reply:{message}"


def test_graph_expand_default_root():
    agent = _AgentWithMemory()
    client = TestClient(create_app(agent))
    r = client.get("/graph/expand")
    assert r.status_code == 200
    assert r.json()["node"]["id"] == "__seed_root__"
    assert agent.memory.calls == ["__seed_root__"]  # 缺省根


def test_graph_expand_existing_id():
    agent = _AgentWithMemory()
    client = TestClient(create_app(agent))
    r = client.get("/graph/expand", params={"node_id": "c1"})
    assert r.status_code == 200
    assert r.json()["node"]["id"] == "c1"


def test_graph_expand_missing_id_returns_404():
    client = TestClient(create_app(_AgentWithMemory()))
    r = client.get("/graph/expand", params={"node_id": "ghost"})
    assert r.status_code == 404


def test_graph_expand_no_memory_returns_503_and_chat_intact():
    """裸 fake agent（仅 chat，无 memory）→ 503，且 /chat 不被破坏。"""
    agent = FakeAgent()
    client = TestClient(create_app(agent))
    r = client.get("/graph/expand")
    assert r.status_code == 503
    r2 = client.post("/chat", json={"message": "hi"})
    assert r2.status_code == 200
    assert r2.json() == {"reply": "reply:hi"}
    assert agent.calls == ["hi"]


def test_graph_expand_memory_without_graph_view_returns_503():
    """memory 在但无 graph_view 属性 → 503（getattr 优雅降级另一支）。"""

    class _BareMemory:
        pass

    class _Agent:
        def __init__(self) -> None:
            self.memory = _BareMemory()

        def chat(self, message: str) -> str:
            return f"reply:{message}"

    client = TestClient(create_app(_Agent()))
    r = client.get("/graph/expand")
    assert r.status_code == 503


# === core-only 安装（无 [agent] extras）下的友好降级（b1）===


def test_app_import_without_fastapi_gives_friendly_hint():
    """core-only（无 fastapi/pydantic）下 import mcs_agent.app 抛带安装提示的 ImportError。

    ``mcs-agent`` 入口在 core-only 安装下应给清晰 ``pip install mcs-core[agent]`` 提示，
    而非裸 ``ImportError: No module named 'fastapi'``。用 subprocess 隔离，
    避免污染主进程 ``sys.modules``。
    """
    code = (
        "import sys\n"
        "sys.modules['fastapi'] = None\n"
        "sys.modules['pydantic'] = None\n"
        "try:\n"
        "    import mcs_agent.app\n"
        "    print('IMPORTED_OK')\n"
        "except ImportError as e:\n"
        "    print('IMPORT_ERROR::' + str(e))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    out = result.stdout
    assert "IMPORT_ERROR::" in out, (
        f"期望 ImportError，实际 stdout={out!r} stderr={result.stderr!r}"
    )
    assert "mcs-core[agent]" in out, f"错误消息缺安装提示：{out!r}"


def test_build_agent_from_env_requires_allow_estimate(monkeypatch, tmp_path):
    cfg = tmp_path / "mcs.yaml"
    cfg.write_text(
        f"write_llm: deepseek_llm\n"
        f"read_llm: deepseek_llm\n"
        f"plugin_configs:\n"
        f"  sqlite_storage:\n"
        f"    path: '{(tmp_path / 'mem.db').as_posix()}'\n"
        f"  deepseek_llm:\n"
        f"    api_key: dummy\n"
        f"    model: deepseek-chat\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MCS_CONFIG", str(cfg))
    monkeypatch.setenv("AGENT_LLM_API_KEY", "sk-test")
    monkeypatch.delenv("MCS_ALLOW_ESTIMATE", raising=False)

    import pytest

    from mcs_agent.app import build_agent_from_env

    with pytest.raises(SystemExit, match="MCS_ALLOW_ESTIMATE=1"):
        build_agent_from_env()


def test_build_agent_from_env_with_allow_estimate_serves_chat_and_graph(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from mcs_agent import app as app_mod
    from mcs_agent.app import build_agent_from_env
    from mcs_agent.llms.openai import OpenAIAgentLLM

    db_path = tmp_path / "mem.db"
    cfg = tmp_path / "mcs.yaml"
    cfg.write_text(
        f"write_llm: deepseek_llm\n"
        f"read_llm: deepseek_llm\n"
        f"token_budget: 4096\n"
        f"plugin_configs:\n"
        f"  sqlite_storage:\n"
        f"    path: '{db_path.as_posix()}'\n"
        f"  deepseek_llm:\n"
        f"    api_key: dummy\n"
        f"    model: deepseek-chat\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MCS_CONFIG", str(cfg))
    monkeypatch.setenv("AGENT_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("MCS_ALLOW_ESTIMATE", "1")

    def fake_create(**kwargs):
        msg = SimpleNamespace(
            model_dump=lambda: {"role": "assistant", "content": "你好，我在。", "tool_calls": None}
        )
        usage = SimpleNamespace(
            prompt_tokens=20,
            completion_tokens=5,
            total_tokens=25,
            completion_tokens_details=None,
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=usage
        )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
    monkeypatch.setattr(OpenAIAgentLLM, "_get_client", lambda self: fake_client)

    agent = build_agent_from_env()
    try:
        assert agent.request_budget.strict is False
        assert agent.memory.view_bytes == 4096
        res = agent.memory.ingest(
            "张三在研发部工作。",
            data={
                "entities": [
                    {"id": "a", "name": "张三", "quote": "张三"},
                    {"id": "b", "name": "研发部", "quote": "研发部"},
                ],
                "facts": [{"text": "张三在研发部工作", "refs": ["a", "b"], "quote": "张三在研发部工作"}],
                "events": [],
            },
        )
        client = TestClient(create_app(agent))
        r_chat = client.post("/chat", json={"message": "你好"})
        assert r_chat.status_code == 200
        assert r_chat.json() == {"reply": "你好，我在。"}

        r_root = client.get("/graph/expand")
        assert r_root.status_code == 200
        ids = {n["id"] for n in r_root.json()["nodes"]}
        assert res["entities"]["a"] in ids

        r_node = client.get("/graph/expand", params={"node_id": res["entities"]["a"]})
        assert r_node.status_code == 200
        assert r_node.json()["node"]["name"] == "张三"
        assert r_node.json()["edges"]

        assert client.get("/graph/expand", params={"node_id": "missing"}).status_code == 404
    finally:
        agent.memory.shutdown()

    import sys
    import types

    closed = []
    fake_agent = SimpleNamespace(memory=SimpleNamespace(shutdown=lambda: closed.append(True)))
    monkeypatch.setattr(app_mod, "build_agent_from_env", lambda: fake_agent)
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        types.SimpleNamespace(run=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop"))),
    )
    try:
        app_mod.run()
    except RuntimeError:
        pass
    assert closed == [True]


def test_chat_maps_typed_errors_without_leaking_secrets():
    from mcs.core.llms.base import OutputTruncated
    from mcs.core.request_budget import BudgetError, TooLarge

    class _StatusError(Exception):
        def __init__(self, status_code: int, message: str):
            super().__init__(message)
            self.status_code = status_code

    cases = [
        (TooLarge("too big"), 413),
        (BudgetError("bad budget"), 400),
        (OutputTruncated("cut"), 502),
        (TimeoutError("slow"), 504),
        (_StatusError(429, "rate limited"), 429),
        (_StatusError(401, "bad key sk-secret-123"), 502),
        (_StatusError(503, "down"), 502),
    ]
    for exc, expected in cases:

        class _Boom:
            def __init__(self, err=exc):
                self._err = err

            def chat(self, message: str) -> str:
                raise self._err

        client = TestClient(create_app(_Boom()), raise_server_exceptions=False)
        resp = client.post("/chat", json={"message": "hi"})
        assert resp.status_code == expected, f"{exc!r} -> {resp.status_code}"
        assert "sk-secret-123" not in resp.text

    oversized = TestClient(create_app(FakeAgent())).post(
        "/chat", json={"message": "a" * 1_000_001}
    )
    assert oversized.status_code == 413


def test_trace_latest_supports_run_id_and_events_hides_universe():
    from mcs_agent.trace import ChatTrace

    class _TracingAgent:
        def __init__(self):
            self.on_trace = None
            self._n = 0

        def chat(self, message: str) -> str:
            self._n += 1
            if callable(self.on_trace):
                self.on_trace(
                    ChatTrace(
                        user_message=message,
                        reply=f"ok-{self._n}",
                        run_id=f"run-{self._n}",
                    )
                )
            return f"ok-{self._n}"

    app = create_app(_TracingAgent())
    client = TestClient(app)
    client.post("/chat", json={"message": "first"})
    client.post("/chat", json={"message": "second"})
    assert client.get("/trace/latest").json()["trace"]["run_id"] == "run-2"
    assert client.get("/trace/latest", params={"run_id": "run-1"}).json()["trace"]["run_id"] == "run-1"
    events_schema = client.get("/openapi.json").json()["paths"]["/events"]["get"]["parameters"]
    assert "universe" not in {p["name"] for p in events_schema}


def test_run_warns_on_non_local_host(monkeypatch, capsys):
    import sys
    import types
    from types import SimpleNamespace

    from mcs_agent import app as app_mod

    fake_agent = SimpleNamespace(memory=SimpleNamespace(shutdown=lambda: None))
    monkeypatch.setattr(app_mod, "build_demo_agent", lambda **k: fake_agent)
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda *a, **k: None))
    app_mod.run(host="0.0.0.0", demo=True)
    assert "unauthenticated" in capsys.readouterr().err
