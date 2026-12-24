import hashlib
import io
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

import mcs_cli
from mcs import Graph, RequestBudget
from mcs.core import local_embedding, models
from mcs.core.index import Embedding, configured_embedding, resolve_embedding
from mcs.stores.graph_store import REALITY
from mcs_agent import Memory
from mcs_mcp.server import HostNativeMCPServer
from tests.graph_helpers import company, counter, provider


class Response(io.BytesIO):
    status = 200
    headers = {}


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("MCS_MODEL_CACHE", str(tmp_path))
    for key in ("MCS_MODEL_DIR", "MCS_MODEL_SOURCE", "MCS_OFFLINE", "MCS_EMBEDDING_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(local_embedding, "installed", lambda: True)
    for key in ("WEIGHTS", "TOKENIZER"):
        name = getattr(models, key)[0]
        monkeypatch.setattr(
            models, key, (name, len(name), hashlib.sha256(name.encode()).hexdigest())
        )
    return models.directory()


def test_lazy_pull_fallback_lock_and_offline(cache, monkeypatch, capsys):
    pytest.importorskip("filelock")
    calls = []

    def fetch(req, timeout):
        calls.append(req.full_url)
        if "huggingface.co" in req.full_url:
            raise OSError("offline")
        return Response(
            next(
                a[0].encode()
                for a in (models.WEIGHTS, models.TOKENIZER)
                if req.full_url.endswith(a[0])
            )
        )

    monkeypatch.setattr(models.urllib.request, "urlopen", fetch)
    enc = resolve_embedding("auto")
    assert not calls and not cache.exists()
    assert mcs_cli.main(["models", "list"]) == 0
    assert not calls
    with ThreadPoolExecutor(3) as pool:
        paths = list(pool.map(models.ensure, [cache] * 3))
    assert paths[0] == paths[1] == paths[2]
    assert len(calls) == 4
    monkeypatch.setenv("MCS_OFFLINE", "1")
    assert mcs_cli.main(["models", "pull", "bge-m3"]) == 0
    assert "verified" in capsys.readouterr().out
    paths[0][0].write_bytes(b"x" * models.WEIGHTS[1])
    with pytest.raises(OSError):
        models.ensure(cache, offline=True)
    assert len(calls) == 4
    assert enc.fingerprint != Embedding().fingerprint


def test_resume_checksum_and_ignored_range(tmp_path, monkeypatch):
    item = ("weights", 4, hashlib.sha256(b"abcd").hexdigest())
    part = tmp_path / "weights.part"
    part.write_bytes(b"ab")

    def fetch(req, timeout):
        assert req.get_header("Range") == "bytes=2-"
        response = Response(b"cd")
        response.status = 206
        response.headers = {"Content-Range": "bytes 2-3/4"}
        return response

    monkeypatch.setattr(models.urllib.request, "urlopen", fetch)
    models.download("https://example.org", tmp_path, item)
    assert (tmp_path / "weights").read_bytes() == b"abcd"
    part.write_bytes(b"ab")
    monkeypatch.setattr(models.urllib.request, "urlopen", lambda *a, **kw: Response(b"bad!"))
    with pytest.raises(OSError, match="SHA-256"):
        models.download("https://example.org", tmp_path, item)
    assert not part.exists() and (tmp_path / "weights").read_bytes() == b"abcd"


def test_modes_sdk_and_mcp(cache, tmp_path, monkeypatch):
    monkeypatch.setenv("MCS_EMBEDDING", "auto")
    monkeypatch.setenv("MCS_EMBEDDING_URL", "http://localhost:11345/v1/embeddings")
    assert configured_embedding().url.startswith("http://localhost")
    assert resolve_embedding("off") is None
    monkeypatch.setenv("MCS_EMBEDDING", "local")
    monkeypatch.setenv("MCS_OFFLINE", "1")
    db = tmp_path / "memory.db"
    with Memory(
        db, embedding="local", llm=provider(lambda _: None), budget=RequestBudget(counter=counter)
    ) as memory:
        g = memory.graph
        doc, data = company()
        g.ingest(doc, data=data)
        assert g.store.rows("SELECT 1 FROM vector_jobs")
        assert "公司甲" in g.search("公司甲", mode="hybrid")
        fingerprint = g.index.encoder.fingerprint
    host = HostNativeMCPServer(str(db))
    try:
        assert host.graph.index.encoder.fingerprint == fingerprint
        assert host.graph.readonly
    finally:
        host.graph.shutdown()
    monkeypatch.setattr(local_embedding, "installed", lambda: False)
    monkeypatch.delenv("MCS_EMBEDDING_URL")
    assert resolve_embedding("auto") is None
    with pytest.raises(ImportError, match="local"):
        resolve_embedding("local")
    assert not cache.exists()


@pytest.mark.skipif(
    not os.getenv("MCS_TEST_LOCAL"), reason="opt-in integration with cached weights"
)
def test_real_local_index_and_reopen(tmp_path, monkeypatch):
    monkeypatch.setenv("MCS_OFFLINE", "1")
    path = tmp_path / "test.db"
    g = Graph(path, embedding="local")
    try:
        doc, data = company(2)
        g.ingest(doc, data=data)
        g.index.refresh(100)
        assert not g.store.rows("SELECT 1 FROM vector_jobs")
    finally:
        g.shutdown()
    g = Graph(path, embedding="local", readonly=True)
    try:
        assert g.index.candidates(["公司甲"], REALITY, "entity", 1)[0]
    finally:
        g.shutdown()
