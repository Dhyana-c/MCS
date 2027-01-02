import json
import re
from types import SimpleNamespace

import pytest

from mcs import RequestBudget
from mcs.core.ingest import EXTRACT, RESOLVE
from mcs_agent import Memory
from tests.graph_helpers import counter, provider


def test_memory_script_imports_resumes_and_reopens(tmp_path):
    source = tmp_path / "documents"
    nested = source / "team"
    nested.mkdir(parents=True)
    file = nested / "decision.md"
    body = "Alice works at Atlas.\r\n"
    file.write_bytes(body.encode("utf-8"))
    (source / "ignore.pdf").write_bytes(b"ignored")
    db = tmp_path / "memory.db"
    extraction_calls = []

    def complete(payload):
        messages = payload["messages"]
        system = messages[0]["content"]
        if system == EXTRACT:
            extraction_calls.append(messages[-1]["content"])
            return {
                "content": json.dumps(
                    {
                        "entities": [
                            {"id": "a", "name": "Alice", "quote": "Alice"},
                            {"id": "b", "name": "Atlas", "quote": "Atlas"},
                        ],
                        "facts": [
                            {"text": body.strip(), "quote": body.strip(), "refs": ["a", "b"]}
                        ],
                        "events": [],
                    }
                )
            }
        if system == RESOLVE:
            return {"content": '{"matches":{}}'}
        return {"content": "Alice works at Atlas."}

    options = {"llm": provider(complete), "budget": RequestBudget(counter=counter)}
    progress = []
    with Memory(db, **options) as memory:
        result = memory.ingest(source, progress=progress.append)
        assert result["stored"] == 1
        assert result["remaining"] == result["rejected"] == 0
        assert progress[0]["remaining"] == 1
        assert progress[-1]["status"] == "indexing"
        assert list((tmp_path / "memory.db.ingest" / "cache").glob("*.json"))

    with Memory(db, **options) as memory:
        assert memory.ingest(source)["stored"] == 0
        hit = memory.graph.search("Alice", mode="keyword", kind="chunk")
        assert "team/decision.md" in hit
        source_id = re.search(r"\[id:(S\w+)\]", hit)[1]
        assert body in memory.graph.read_source(source_id, scope="document")
        assert memory.query("Where does Alice work?") == "Alice works at Atlas."
        with pytest.raises(ValueError, match=".txt or .md"):
            memory.ingest(source / "ignore.pdf")

    assert extraction_calls == [body]


def test_memory_from_env_reads_dotenv_and_keeps_budget_opt_in(tmp_path, monkeypatch):
    from mcs.core import config_env

    monkeypatch.chdir(tmp_path)
    dotenv = tmp_path / ".env"
    dotenv.write_text("MCS_PROVIDER=ollama\nMCS_MODEL=local-test\n", encoding="utf-8")
    monkeypatch.setattr(config_env, "os", SimpleNamespace(environ={}))
    with pytest.raises(ValueError, match="MCS_ALLOW_ESTIMATE"):
        Memory.from_env()
    assert not (tmp_path / "memory.db").exists()
    dotenv.write_text(
        "MCS_PROVIDER=ollama\nMCS_MODEL=local-test\nMCS_ALLOW_ESTIMATE=1\n",
        encoding="utf-8",
    )
    with Memory.from_env() as memory:
        assert memory.graph.budget.strict is False
    assert (tmp_path / "memory.db").is_file()


def test_memory_query_result_returns_answer_with_trace(tmp_path):
    db = tmp_path / "memory.db"
    options = {"llm": provider(lambda payload: {"content": "Alice works at Atlas."}),
               "budget": RequestBudget(counter=counter)}
    with Memory(db, **options) as memory:
        memory.graph.ingest(
            "Alice works at Atlas.", doc="alice", data={"entities": [], "facts": [], "events": []}
        )
        answer = memory.query_result("Where does Alice work?")
        assert answer.text == memory.query("Where does Alice work?") == "Alice works at Atlas."
        assert answer.termination and answer.llm_calls >= 1 and answer.trace is not None
        assert answer.used_refs == tuple(answer.trace.used_refs)
