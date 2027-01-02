"""Vectors are optional: nothing in the default build and read path needs numpy or an embedding service."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

from mcs import Embedding, Graph, RequestBudget

REPO = Path(__file__).resolve().parents[1]
EMPTY = {"entities": [], "facts": [], "events": []}


def test_bare_install_imports_and_builds_without_vector_packages(tmp_path):
    """``pip install mcs-core`` alone: imports succeed and keyword search answers without numpy."""
    code = textwrap.dedent(
        """
        import importlib.abc, importlib.util, sys
        sys.path.insert(0, {repo!r})
        blocked = {{"numpy", "onnxruntime", "tokenizers"}}
        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in blocked:
                    raise ModuleNotFoundError("blocked for test: " + name)
                return None
        sys.meta_path.insert(0, Block())
        real = importlib.util.find_spec
        importlib.util.find_spec = lambda name, package=None: (
            None if name.split(".")[0] in blocked else real(name, package)
        )
        for module in ("mcs", "mcs_agent.retrieval", "mcs_mcp.hooks", "mcs_mcp.server"):
            importlib.import_module(module)
        from mcs import Graph, RequestBudget
        from mcs.core.index import configured_embedding, resolve_embedding
        assert resolve_embedding(None) is None and configured_embedding() is None
        graph = Graph({db!r}, llm=None, budget=RequestBudget(strict=False))
        graph.ingest("Alice works at Atlas.", doc="a.md", data={{"entities": [], "facts": [], "events": []}})
        assert "Atlas" in graph.search("Atlas", mode="hybrid")
        assert "Atlas" in graph.search("Alice", mode="vector")  # degrades to keyword search
        assert graph.index.refresh(16) == 0 and graph.recall(1).count("Atlas") == 1
        graph.shutdown()
        print("ok")
        """
    ).format(repo=str(REPO), db=str(tmp_path / "memory.db"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("MCS_EMBEDDING")}
    env["MCS_NO_DOTENV"] = "1"
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith("ok")


def test_embedding_is_off_unless_requested(tmp_path, monkeypatch):
    from mcs.core.index import configured_embedding, resolve_embedding

    monkeypatch.delenv("MCS_EMBEDDING", raising=False)
    monkeypatch.delenv("MCS_EMBEDDING_URL", raising=False)
    assert resolve_embedding(None) is None
    assert configured_embedding() is None
    assert configured_embedding(mode="off") is None
    assert isinstance(configured_embedding(vectors=True), Embedding)


def test_write_and_search_survive_a_dead_embedding_service(tmp_path, caplog):
    """An opted-in vector service that is down must not block writes; search falls back to keywords."""
    dead = Embedding(url="http://127.0.0.1:1/v1/embeddings", timeout=0.5)
    graph = Graph(
        tmp_path / "memory.db", llm=None, embedding=dead, budget=RequestBudget(strict=False)
    )
    try:
        result = graph.ingest("Alice works at Atlas.", doc="a.md", data=dict(EMPTY))
        assert result["source"].startswith("S") and not result.get("duplicate")
        hits = graph.search("Alice", mode="hybrid", limit=3)
        assert hits.startswith("[partial index unavailable; supplemented with keyword search]")
        assert "Alice works at Atlas." in hits
        assert "falling back to lexical search" in caplog.text
        assert graph.store.rows("SELECT count(*) FROM vector_jobs")[0][0] >= 1
    finally:
        graph.shutdown()


def test_quick_start_build_command_does_not_require_vectors():
    text = (REPO / "docs" / "getting-started.md").read_text(encoding="utf-8")
    default_build = next(line for line in text.splitlines() if "mcs ingest ./articles" in line)
    assert "--vectors" not in default_build
    assert "--vectors" in text  # still documented, as an opt-in
