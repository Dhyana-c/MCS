"""FastAPI backend and built-in four-panel Web UI for ``mcs_agent``.

- ``create_app(agent)`` mounts ``/health``, ``/chat``, ``/graph/expand``, ``/ingest``,
  ``/demo/load``, ``/events``, ``/source``, ``/trace/latest``, ``/meta``, and ``static/index.html``.
- ``register_base_routes(app, agent)`` keeps ``POST /chat`` returning ``{"reply": ...}`` so
  downstream apps (such as ``mcs-mem``) and existing clients stay fully compatible.
- ``build_agent_from_env()`` supports both the unified ``MCS_*`` variables (plus ``.env``)
  and legacy ``MCS_CONFIG`` + ``AGENT_LLM_*`` settings.
- ``build_demo_agent()`` starts the full four-panel experience offline with zero API keys.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Protocol

try:
    from fastapi import FastAPI, HTTPException
    from fastapi.staticfiles import StaticFiles
    from pydantic import BaseModel
except ImportError as exc:  # pragma: no cover - core-only install
    raise ImportError(
        "mcs_agent.app depends on fastapi / pydantic (HTTP backend). "
        'Install with: pip install "mcs-core[agent]"'
    ) from exc

from mcs.core.config_env import resolve_settings
from mcs.core.graph import Graph
from mcs.core.index import configured_embedding
from mcs.core.llms.base import OutputTruncated
from mcs.core.quickstart import get_quickstart_story, load_quickstart_demo
from mcs.core.request_budget import BudgetError, RequestBudget, TooLarge
from mcs.entities.config import MCSConfig
from mcs.stores.graph_store import REALITY
from mcs_agent.builder import AgentBuilder, AgentConfig, LLMConfig
from mcs_agent.loop import MemoryAgent
from mcs_agent.trace import ChatTrace

__all__ = [
    "create_app",
    "register_base_routes",
    "build_agent_from_env",
    "build_demo_agent",
    "run",
    "ChatRequest",
    "ChatResponse",
    "IngestRequest",
    "DemoLoadRequest",
]

_trace_logger = logging.getLogger(__name__ + ".trace")
_trace_logger.setLevel(logging.INFO)
if not _trace_logger.handlers:
    _trace_logger.addHandler(logging.StreamHandler())
    _trace_logger.propagate = False
_logger = logging.getLogger(__name__)
_MAX_CACHED_TRACES = 64
_MAX_CHAT_CHARS = 1_000_000
_MAX_INGEST_CHARS = 10_000_000
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    reply: str


class IngestRequest(BaseModel):
    title: str = ""
    text: str


class DemoLoadRequest(BaseModel):
    lang: str = "en"


class _AgentProto(Protocol):
    def chat(self, user_message: str) -> str: ...


def serialize_trace(chat_trace: ChatTrace | None) -> dict[str, Any] | None:
    if chat_trace is None:
        return None
    return {
        "user_message": chat_trace.user_message,
        "reply": chat_trace.reply,
        "termination": chat_trace.termination,
        "run_id": chat_trace.run_id,
        "total_latency_ms": round(chat_trace.total_latency_ms, 1),
        "total_tokens": chat_trace.total_tokens,
        "used_refs": list(chat_trace.used_refs),
        "evidence": dict(chat_trace.evidence),
        "llm_calls": [
            {
                "model": c.model,
                "latency_ms": round(c.latency_ms, 1),
                "tool_call_names": list(c.tool_call_names),
                "prompt_tokens": c.token_usage.prompt_tokens if c.token_usage else None,
                "completion_tokens": c.token_usage.completion_tokens if c.token_usage else None,
                "total_tokens": c.token_usage.total_tokens if c.token_usage else None,
                "reasoning_tokens": c.token_usage.reasoning_tokens if c.token_usage else None,
            }
            for c in chat_trace.llm_calls
        ],
        "tool_calls": [
            {
                "tool_name": t.tool_name,
                "args_summary": t.args_summary,
                "result_summary": t.result_summary,
                "latency_ms": round(t.latency_ms, 1),
                "error": t.error,
            }
            for t in chat_trace.tool_calls
        ],
        "source_flow": list(chat_trace.source_flow[-40:]),
        "context_events": [
            {
                "kind": e.kind,
                "detail": e.detail,
                **({"stub_no": e.stub_no} if e.stub_no is not None else {}),
                **({"tokens_before": e.tokens_before} if e.tokens_before is not None else {}),
                **({"tokens_after": e.tokens_after} if e.tokens_after is not None else {}),
            }
            for e in chat_trace.context_events
        ],
    }


def _attach_trace_hook(app: FastAPI, agent: Any) -> None:
    app.state.last_trace = None
    app.state.traces = OrderedDict()
    app.state.trace_lock = threading.Lock()
    existing = getattr(agent, "on_trace", None)
    if not hasattr(agent, "on_trace"):
        return

    def _capture(chat_trace: ChatTrace) -> None:
        serialized = serialize_trace(chat_trace)
        with app.state.trace_lock:
            app.state.last_trace = serialized
            if serialized and serialized.get("run_id"):
                app.state.traces[serialized["run_id"]] = serialized
                app.state.traces.move_to_end(serialized["run_id"])
                while len(app.state.traces) > _MAX_CACHED_TRACES:
                    app.state.traces.popitem(last=False)
        if callable(existing):
            existing(chat_trace)

    agent.on_trace = _capture


def _chat_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, TooLarge):
        return HTTPException(status_code=413, detail=str(exc))
    if isinstance(exc, BudgetError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, OutputTruncated):
        return HTTPException(status_code=502, detail="Upstream LLM output was truncated.")
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    if status in (401, 403) or name in ("AuthenticationError", "PermissionDeniedError"):
        return HTTPException(status_code=502, detail="Upstream LLM authentication failed.")
    if status == 429 or name == "RateLimitError":
        return HTTPException(status_code=429, detail="Upstream LLM rate limit exceeded.")
    if isinstance(exc, TimeoutError) or name == "APITimeoutError":
        return HTTPException(status_code=504, detail="Upstream LLM request timed out.")
    if status in (500, 502, 503, 504) or name in ("APIConnectionError", "InternalServerError"):
        return HTTPException(status_code=502, detail="Upstream LLM service unavailable.")
    return HTTPException(status_code=500, detail=f"Internal error ({name})")


def register_base_routes(app: FastAPI, agent: _AgentProto) -> None:
    """Register core API routes BEFORE mounting static files at ``/``."""

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/meta")
    def meta() -> dict[str, Any]:
        memory = getattr(agent, "memory", None)
        summary = ""
        if callable(getattr(memory, "graph_summary", None)):
            summary = memory.graph_summary()
        lang = getattr(app.state, "demo_lang", "en")
        story = get_quickstart_story(lang if lang in ("en", "zh") else "en")
        return {
            "mode": getattr(app.state, "mode", "live"),
            "lang": lang,
            "summary": summary,
            "sample_questions": [story.question, story.unanswerable_question]
            if app.state.mode == "demo"
            else [],
        }

    @app.post("/chat", response_model=ChatResponse)
    def chat(req: ChatRequest) -> ChatResponse:
        if len(req.message) > _MAX_CHAT_CHARS:
            raise HTTPException(
                status_code=413, detail=f"message exceeds {_MAX_CHAT_CHARS} characters"
            )
        try:
            reply = agent.chat(req.message)
        except HTTPException:
            raise
        except Exception as exc:
            _logger.warning("POST /chat failed", exc_info=True)
            raise _chat_http_error(exc) from exc
        return ChatResponse(reply=reply)

    @app.get("/trace/latest")
    def trace_latest(run_id: str | None = None) -> dict[str, Any]:
        lock = getattr(app.state, "trace_lock", None)
        traces = getattr(app.state, "traces", None)
        if lock is not None:
            with lock:
                if run_id and isinstance(traces, dict):
                    return {"trace": traces.get(run_id)}
                return {"trace": getattr(app.state, "last_trace", None)}
        return {"trace": getattr(app.state, "last_trace", None)}

    @app.post("/ingest")
    def ingest(req: IngestRequest) -> dict[str, Any]:
        if len(req.text) > _MAX_INGEST_CHARS:
            raise HTTPException(
                status_code=413, detail=f"text exceeds {_MAX_INGEST_CHARS} characters"
            )
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text must not be empty")
        if getattr(app.state, "mode", "live") == "demo":
            raise HTTPException(
                status_code=400,
                detail="Offline demo mode has no LLM configured. Set MCS_API_KEY and restart without --demo to ingest custom documents.",
            )
        memory = getattr(agent, "memory", None)
        ingest_doc = getattr(memory, "ingest_document", None)
        if not callable(ingest_doc):
            raise HTTPException(status_code=503, detail="ingest unavailable")
        title = req.title.strip() or f"note-{hashlib.sha256(text.encode()).hexdigest()[:16]}.txt"
        try:
            # The web UI ingests into the default space only; multi-universe is not a product feature.
            chunks = ingest_doc(text, title, REALITY)
        except ValueError as exc:
            if str(exc) in {
                "Changed document or chunk layout requires a new version",
                "Changed chunk requires a new document version",
                "Existing chunks differ from supplied document",
            }:
                raise HTTPException(
                    status_code=409, detail="Document name already in use. Choose another name."
                ) from exc
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise HTTPException(
                status_code=400, detail="Extraction returned an unexpected structure; try again."
            ) from exc
        return {
            "ok": True,
            "title": title,
            "chunks": len(chunks),
            "entities": sum(len(c.get("entities", {})) for c in chunks),
            "facts": sum(len(c.get("facts", [])) for c in chunks),
            "events": sum(len(c.get("events", [])) for c in chunks),
            "summary": memory.graph_summary()
            if callable(getattr(memory, "graph_summary", None))
            else "",
        }

    @app.post("/demo/load")
    def demo_load(req: DemoLoadRequest | None = None) -> dict[str, Any]:
        if app.state.mode != "demo":
            raise HTTPException(status_code=403, detail="Start with --demo to load sample data.")
        memory = getattr(agent, "memory", None)
        if not isinstance(memory, Graph):
            raise HTTPException(status_code=503, detail="native Graph unavailable")
        lang = req.lang if req and req.lang in ("en", "zh") else "en"
        loaded = load_quickstart_demo(memory, lang=lang)
        agent.demo_lang = app.state.demo_lang = lang
        return {
            "ok": True,
            "lang": lang,
            "documents": loaded["documents"],
            "summary": loaded["summary"],
            "question": loaded["question"],
            "unanswerable_question": loaded["unanswerable_question"],
        }

    @app.get("/graph/expand")
    def graph_expand(node_id: str = "__seed_root__") -> dict:
        graph_view = getattr(getattr(agent, "memory", None), "graph_view", None)
        if not callable(graph_view):
            raise HTTPException(status_code=503, detail="graph view unavailable")
        result = graph_view(node_id)
        if result is None:
            raise HTTPException(status_code=404, detail="node not found")
        return result

    @app.get("/events")
    def list_events(limit: int = 20) -> dict[str, Any]:
        memory = getattr(agent, "memory", None)
        store = getattr(memory, "store", None)
        if store is None or not callable(getattr(store, "rows", None)):
            raise HTTPException(status_code=503, detail="events unavailable")
        safe_limit = max(1, min(int(limit), 100))
        rows = store.rows(
            "SELECT id, raw, content, start, anchor FROM active_events "
            "WHERE universe=? ORDER BY COALESCE(start, recorded) DESC, id LIMIT ?",
            REALITY,
            safe_limit,
        )
        return {
            "events": [
                {"id": r[0], "raw": r[1], "content": r[2], "start": r[3], "anchor": r[4]}
                for r in rows
            ]
        }

    @app.get("/source")
    def read_source(node_id: str, scope: str = "context", limit: int = 5) -> dict[str, Any]:
        memory = getattr(agent, "memory", None)
        reader = getattr(memory, "read_source", None)
        if not callable(reader):
            raise HTTPException(status_code=503, detail="source reader unavailable")
        try:
            text = reader(node_id, scope=scope, limit=limit)
        except ValueError as exc:
            msg = str(exc).lower()
            status = 400 if ("unknown" in msg or "invalid" in msg) and "scope" in msg else 500
            raise HTTPException(status_code=status, detail=f"{type(exc).__name__}: {exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=404, detail=f"{type(exc).__name__}: {exc}") from exc
        return {"node_id": node_id, "scope": scope, "text": text}


def create_app(agent: _AgentProto, *, mode: str = "live", demo_lang: str = "en") -> FastAPI:
    """Create the FastAPI app serving the API routes and built-in four-panel Web UI."""
    app = FastAPI(title="MCS Memory Agent")
    app.state.agent = agent
    app.state.mode = mode
    app.state.demo_lang = getattr(agent, "demo_lang", demo_lang) if mode == "demo" else demo_lang
    _attach_trace_hook(app, agent)

    register_base_routes(app, agent)

    static_dir = Path(__file__).parent / "static"
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    return app


def _log_trace_summary(chat_trace: ChatTrace) -> None:
    summary = {
        "llm_calls": len(chat_trace.llm_calls),
        "tool_calls": len(chat_trace.tool_calls),
        "tool_names": [t.tool_name for t in chat_trace.tool_calls],
        "total_latency_ms": round(chat_trace.total_latency_ms, 1),
        "total_tokens": chat_trace.total_tokens,
        "user_message_len": len(chat_trace.user_message),
        "reply_len": len(chat_trace.reply),
    }
    _trace_logger.info("ChatTrace: %s", json.dumps(summary, ensure_ascii=False))


def build_demo_agent(*, db_path: str = ":memory:", lang: str = "en") -> MemoryAgent:
    """Construct a zero-API-key offline ``MemoryAgent`` preloaded with the quickstart story."""
    graph = Graph(db_path)
    load_quickstart_demo(graph, lang=lang)

    def demo_llm(messages: list[dict], tools: list[dict]) -> dict:
        lang = agent.demo_lang
        story = get_quickstart_story(lang)
        seed = "Alice" if lang == "en" else "张三"
        dept = "Platform Group" if lang == "en" else "智能平台组"
        user_text = str(messages[-1].get("content") or "") if messages else ""
        question_line = user_text.split("\n", 1)[0].lower()
        if question_line not in {story.question.lower(), story.unanswerable_question.lower()}:
            return {
                "content": (
                    "Offline demo: choose a sample question or start live mode for other questions."
                    if lang == "en"
                    else "离线演示仅支持示例问题，自由提问请使用真实模型。"
                ),
                "tool_calls": [],
            }
        is_unanswerable = question_line == story.unanswerable_question.lower()
        m = re.search(r'"archive_size"\s*:\s*(\d+)', user_text)
        archive_size = int(m.group(1)) if m else 0
        if archive_size == 0:
            if is_unanswerable:
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "demo_tc_1",
                            "type": "function",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps(
                                    {"query": "Bob" if lang == "en" else "李四", "mode": "keyword"},
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    ],
                }
            return {
                "content": None,
                "tool_calls": [
                    {
                        "id": "demo_tc_1",
                        "type": "function",
                        "function": {
                            "name": "search",
                            "arguments": json.dumps(
                                {"query": seed, "mode": "keyword"}, ensure_ascii=False
                            ),
                        },
                    },
                    {
                        "id": "demo_tc_2",
                        "type": "function",
                        "function": {
                            "name": "timeline",
                            "arguments": json.dumps({"limit": 10}, ensure_ascii=False),
                        },
                    },
                ],
            }
        if not is_unanswerable and archive_size < 3:
            return {
                "content": None,
                "tool_calls": [
                    {
                        "id": "demo_tc_3",
                        "type": "function",
                        "function": {
                            "name": "search",
                            "arguments": json.dumps(
                                {"query": dept, "mode": "keyword"}, ensure_ascii=False
                            ),
                        },
                    }
                ],
            }
        return {
            "content": story.mock_unanswerable if is_unanswerable else story.mock_answer,
            "tool_calls": [],
        }

    agent = MemoryAgent(
        graph,
        demo_llm,
        max_turns=6,
        request_budget=RequestBudget(strict=False),
        on_trace=_log_trace_summary,
    )
    agent.demo_lang = lang
    return agent


def build_agent_from_env(
    *,
    db_path: str | None = None,
    allow_estimate: bool | None = None,
    embedding: Any | None = None,
    embedding_mode: str | None = None,
) -> MemoryAgent:
    """Build a production ``MemoryAgent`` from unified ``MCS_*`` vars or legacy ``MCS_CONFIG``."""
    settings = resolve_settings(db_path=db_path, allow_estimate=allow_estimate)
    config_path = os.environ.get("MCS_CONFIG")
    if embedding_mode == "off":
        resolved_embedding = None
    elif embedding is not None:
        resolved_embedding = embedding
    else:
        resolved_embedding = configured_embedding(mode=embedding_mode)

    if config_path:
        api_key = os.environ.get("AGENT_LLM_API_KEY") or settings.api_key
        if not settings.has_credentials and settings.provider != "ollama":
            raise SystemExit("AGENT_LLM_API_KEY (or MCS_API_KEY / MCS_AUTH_TOKEN) env var not set.")
        if not settings.allow_estimate:
            raise SystemExit(
                "Strict request budget requires a trusted counter via Python "
                "`create_app(create_agent(..., budget=RequestBudget(counter=...)))`, "
                "or set MCS_ALLOW_ESTIMATE=1 to opt in to UTF-8 byte estimation."
            )
        mcs_config = MCSConfig.from_file(config_path)
        sqlite_cfg = mcs_config.plugin_configs.get("sqlite_storage")
        if isinstance(sqlite_cfg, dict) and sqlite_cfg.get("path"):
            raw_db = str(sqlite_cfg["path"])
            if raw_db != ":memory:" and not Path(raw_db).is_absolute():
                mcs_config = AgentBuilder._with_db_path(
                    mcs_config, str((Path(config_path).resolve().parent / raw_db).resolve())
                )
        model = os.environ.get("AGENT_LLM_MODEL") or settings.model
        base_url = os.environ.get("AGENT_LLM_BASE_URL") or settings.base_url
        provider = os.environ.get("AGENT_LLM_PROVIDER") or settings.provider
        llm = LLMConfig(
            provider=provider,
            model=model,
            api_key=api_key,
            auth_token=settings.auth_token,
            base_url=base_url,
        )
        config = AgentConfig(
            llm=llm,
            embedding=resolved_embedding,
            mcs_config=mcs_config,
            db_path=db_path,
            request_budget=RequestBudget(strict=False),
            on_trace=_log_trace_summary,
        )
        return AgentBuilder(config).build()

    if not settings.model or not settings.has_credentials:
        raise SystemExit(
            "Configure MCS_PROVIDER, MCS_MODEL, and MCS_API_KEY (or copy .env.example to .env). "
            "Or run `mcs serve --demo` to explore offline without an API key."
        )
    if not settings.allow_estimate:
        raise SystemExit(
            "Strict request budget requires a trusted counter via Python "
            "`create_app(create_agent(..., budget=RequestBudget(counter=...)))`, "
            "or set MCS_ALLOW_ESTIMATE=1 (or pass --allow-estimate) to opt in to UTF-8 byte estimation."
        )
    llm = LLMConfig(
        provider=settings.provider,
        model=settings.model,
        api_key=settings.api_key,
        base_url=settings.base_url,
        auth_token=settings.auth_token,
    )
    config = AgentConfig(
        llm=llm,
        embedding=resolved_embedding,
        db_path=settings.db_path,
        request_budget=RequestBudget(strict=False),
        on_trace=_log_trace_summary,
    )
    return AgentBuilder(config).build()


def run(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    db_path: str | None = None,
    demo: bool = False,
    allow_estimate: bool = False,
    demo_lang: str = "en",
    embedding: Any | None = None,
    embedding_mode: str | None = None,
) -> None:
    """Start uvicorn serving the built-in four-panel Web UI."""
    import uvicorn

    if host not in _LOCAL_HOSTS:
        sys.stderr.write(
            f"warning: binding MCS Web UI to {host!r} exposes an unauthenticated server. "
            "Do not expose it to untrusted networks without a reverse proxy and auth.\n"
        )

    if demo:
        agent = build_demo_agent(db_path=db_path or ":memory:", lang=demo_lang)
        mode = "demo"
    else:
        if db_path is None and not allow_estimate and embedding is None and embedding_mode is None:
            agent = build_agent_from_env()
        else:
            agent = build_agent_from_env(
                db_path=db_path,
                allow_estimate=True if allow_estimate else None,
                embedding=embedding,
                embedding_mode=embedding_mode,
            )
        mode = "live"
    try:
        app = create_app(agent, mode=mode, demo_lang=demo_lang)
        uvicorn.run(app, host=host, port=port)
    finally:
        memory = getattr(agent, "memory", None)
        shutdown = getattr(memory, "shutdown", None)
        if callable(shutdown):
            shutdown()
