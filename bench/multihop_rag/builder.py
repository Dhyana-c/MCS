"""MultiHop-RAG shared native Graph construction and resumable ingest."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from bench.multihop_rag.data import MultiHopDoc
from mcs import MCSConfig, RequestBudget
from mcs.presets import Phase1Builder

logger = logging.getLogger(__name__)


def chunk_body(title: str, body: str, max_chunks: int = 8) -> list[str]:
    """Split body into bounded paragraph/sentence chunks and prefix its title."""
    parts = [p.strip() for p in re.split(r"\n{1,}", body) if p.strip()]
    if not parts:
        parts = [body.strip()] if body.strip() else []
    chunks: list[str] = []
    for p in parts:
        if len(p) > 1200:
            buf = ""
            for s in re.split(r"(?<=[.!?])\s+", p):
                if buf and len(buf) + len(s) > 1200:
                    chunks.append(buf.strip())
                    buf = ""
                buf += " " + s
            if buf.strip():
                chunks.append(buf.strip())
        else:
            chunks.append(p)
    chunks = [c for c in chunks if c][:max_chunks]
    if chunks:
        chunks[0] = f"{title}: {chunks[0]}"
    return chunks


def _attach_llm_recorder(mcs: Any, record_path: str) -> None:
    """Record every native Writer model call, including calls made by resolver groups."""
    Path(record_path).parent.mkdir(parents=True, exist_ok=True)
    fh = open(record_path, "a", encoding="utf-8")
    lock = threading.Lock()
    writer = mcs.graph.writer
    original = writer.complete

    def complete(system: str, user: str):
        started = time.perf_counter()
        try:
            output, usage = original(system, user)
        except Exception as exc:
            record = {
                "model": getattr(writer.llm, "model", None),
                "system": system,
                "user": user,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                "parse_error": f"{type(exc).__name__}: {exc}",
            }
            with lock:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
            raise
        record = {
            "model": getattr(writer.llm, "model", None),
            "system": system,
            "user": user,
            "raw": output,
            "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            "usage": {
                key: getattr(usage, key, None)
                for key in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "visible_tokens")
            }
            if usage is not None
            else None,
        }
        with lock:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
        return output, usage

    writer.complete = complete
    original_close = mcs.graph.shutdown

    def shutdown() -> None:
        try:
            original_close()
        finally:
            with lock:
                fh.close()

    mcs.graph.shutdown = shutdown


def _make_mcs(
    llm: str,
    db_path: str,
    *,
    token_budget: int = 8000,
    record_path: str | None = None,
    rerank: bool = False,
    rerank_top_n: int | None = None,
    rerank_min_score: float = 0.0,
    max_accumulated_nodes: int | None = None,
    max_rounds: int | None = None,
    llm_config: dict | None = None,
) -> Any:
    """Build the established MCS facade over one native Graph.

    Offline document reranking is configured by the evaluation runner, not here.
    Retired traversal knobs fail explicitly instead of being silently discarded.
    """
    if max_accumulated_nodes is not None or max_rounds is not None:
        raise NotImplementedError("Legacy traversal limits have no native Graph equivalent")
    _ = (rerank, rerank_top_n, rerank_min_score)  # Offline evaluation-only options.
    config = MCSConfig.knowledge_graph(write_llm=llm, read_llm=llm)
    config.token_budget = token_budget
    config.plugin_configs["sqlite_storage"] = {"path": db_path}
    values: dict[str, Any] = {}
    if llm == "deepseek":
        dc = (llm_config or {}).get("deepseek", {})
        values = {
            "api_key": dc.get("api_key") or os.environ.get("DEEPSEEK_API_KEY", ""),
            "model": dc.get("model") or os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
            "base_url": dc.get("base_url")
            or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        }
        if dc.get("thinking") is not None:
            values["think"] = dc["thinking"]
    elif llm == "claude":
        cc = (llm_config or {}).get("claude", {})
        values = {
            "auth_token": cc.get("auth_token", ""),
            "base_url": cc.get("base_url", "https://api.anthropic.com"),
            "model": cc.get("model", "claude-3-5-sonnet-latest"),
        }
    elif llm == "ollama":
        values = {
            "base_url": os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
            "model": os.environ.get("OLLAMA_MODEL", ""),
            "think": os.environ.get("OLLAMA_THINK", "0").lower() in ("1", "true", "yes"),
        }
    else:
        raise ValueError(f"Unknown native LLM backend: {llm}")

    # These legacy transport controls cannot be applied to the native adapters yet.
    # Surface that limitation before constructing a graph rather than changing semantics.
    supplied = (llm_config or {}).get(llm, {})
    unsupported = {"timeout", "max_tokens", "num_ctx"} & set(supplied)
    if llm == "ollama" and os.environ.get("OLLAMA_NUM_CTX"):
        unsupported.add("num_ctx")
    if unsupported:
        raise NotImplementedError(f"Unsupported native LLM settings: {sorted(unsupported)}")
    config.plugin_configs[f"{llm}_llm"] = values
    mcs = Phase1Builder(config, budget=RequestBudget(strict=False)).build()
    if record_path:
        _attach_llm_recorder(mcs, record_path)
    return mcs


def _already_ingested(mcs: Any, doc: str, chunk: str, body: str) -> bool:
    rows = mcs.store.rows(
        "SELECT hash FROM documents WHERE universe='__reality__' AND doc=? AND chunk=?",
        doc,
        chunk,
    )
    if not rows:
        return False
    expected = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if rows[0][0] != expected:
        raise ValueError(f"Changed source for existing chunk: {doc}/{chunk}")
    return True


def build_shared_graph(
    docs: list[MultiHopDoc],
    llm: str = "deepseek",
    db_path: str = "./multihop_bench.db",
    max_chunks_per_doc: int = 8,
    *,
    whole_doc: bool = False,
    token_budget: int = 8000,
    record_path: str | None = None,
    rerank: bool = False,
    rerank_top_n: int | None = None,
    rerank_min_score: float = 0.0,
    max_accumulated_nodes: int | None = None,
    max_rounds: int | None = None,
    llm_config: dict | None = None,
) -> Any:
    """Ingest all documents into one Graph; commits are synchronous and resumable."""
    mcs = _make_mcs(
        llm,
        db_path,
        token_budget=token_budget,
        record_path=record_path,
        rerank=rerank,
        rerank_top_n=rerank_top_n,
        rerank_min_score=rerank_min_score,
        max_accumulated_nodes=max_accumulated_nodes,
        max_rounds=max_rounds,
        llm_config=llm_config,
    )
    total = len(docs)
    skipped = 0
    try:
        for di, doc in enumerate(docs, 1):
            if whole_doc:
                body = (doc.body or "").strip()
                units = [f"{doc.title}: {body}".strip()] if (body or doc.title) else []
            else:
                units = chunk_body(doc.title, doc.body, max_chunks_per_doc)
            for ci, text in enumerate(units):
                if _already_ingested(mcs, doc.title, str(ci), text):
                    skipped += 1
                    continue
                mcs.ingest(
                    text,
                    doc_id=doc.title,
                    chunk_id=str(ci),
                    section_title=doc.title,
                )
            if di == 1 or di % 5 == 0 or di == total:
                print(f"  building graph: {di}/{total} docs (skipped {skipped})")
    except BaseException:
        mcs.shutdown()
        raise
    return mcs
