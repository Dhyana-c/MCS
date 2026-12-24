"""Environment and installation diagnostics (offline by default)."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from mcs.core.config_env import resolve_settings, supported_providers
from mcs.core.llms import build_llm
from mcs.core.request_budget import RequestBudget, request_scope
from mcs.stores.graph_store import storage_layout

_REQUIRED = ("openai", "jieba", "ujson", "tiktoken")
_OPTIONAL = ("numpy", "anthropic", "yaml", "fastapi", "uvicorn", "pydantic", "mcp")


def _probe_embedding(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps({"model": "bge-m3", "input": ["ping"]}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, f"reachable (HTTP {resp.status})"
    except urllib.error.HTTPError as exc:
        return False, f"unavailable (HTTP {exc.code})"
    except Exception as exc:
        return False, f"unavailable ({type(exc).__name__}; optional, keyword fallback active)"


def run_doctor(*, db_path: str | None = None, live: bool = False) -> dict:
    """Inspect Python, dependencies, config, database, embedding service, and budget."""
    settings = resolve_settings(db_path=db_path)
    checks: list[dict] = []

    py_ok = sys.version_info >= (3, 10)
    checks.append(
        {
            "name": "python",
            "status": "ok" if py_ok else "error",
            "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        }
    )

    missing_req = [m for m in _REQUIRED if importlib.util.find_spec(m) is None]
    checks.append(
        {
            "name": "core_deps",
            "status": "ok" if not missing_req else "error",
            "detail": "all installed" if not missing_req else f"missing: {', '.join(missing_req)}",
        }
    )

    present_opt = [m for m in _OPTIONAL if importlib.util.find_spec(m) is not None]
    missing_opt = [m for m in _OPTIONAL if importlib.util.find_spec(m) is None]
    checks.append(
        {
            "name": "optional_deps",
            "status": "ok",
            "detail": (
                f"installed: {', '.join(present_opt) or 'none'}"
                + (f" | missing: {', '.join(missing_opt)}" if missing_opt else "")
            ),
        }
    )

    providers = supported_providers()
    if settings.provider not in providers:
        model_status = "error"
        model_detail = f"unsupported provider={settings.provider!r}; expected {providers}"
    elif not settings.model:
        model_status = "warn"
        model_detail = f"provider={settings.provider}, model unset (set MCS_MODEL)"
    elif not settings.has_credentials:
        model_status = "warn"
        model_detail = (
            f"provider={settings.provider}, model={settings.model}, API key unset (set MCS_API_KEY)"
        )
    else:
        model_status = "ok"
        model_detail = (
            f"provider={settings.provider}, model={settings.model}, "
            f"base_url={settings.base_url or 'default'}, credentials=configured"
        )
    checks.append({"name": "llm_config", "status": model_status, "detail": model_detail})

    db = Path(settings.db_path)
    try:
        layout = storage_layout(db)
        if layout is None:
            db_status, db_detail = "ok", f"{db} (new/empty, will initialize as native Graph)"
        elif layout == "graph":
            db_status, db_detail = "ok", f"{db} (native Graph)"
        else:
            db_status = "warn"
            db_detail = f"{db} (legacy plugin DB; run `mcs migrate --allow-estimate --source OLD --target NEW`)"
    except Exception as exc:
        db_status, db_detail = "error", f"{db} ({type(exc).__name__}: {exc})"
    checks.append({"name": "database", "status": db_status, "detail": db_detail})

    mode = os.getenv("MCS_EMBEDDING", "http")
    emb_ok = False
    if mode == "http" or (mode == "auto" and os.getenv("MCS_EMBEDDING_URL")):
        emb_ok, detail = (
            _probe_embedding(settings.embedding_url) if live else (False, "not probed (use --live)")
        )
        emb_detail = f"{settings.embedding_url} — {detail}"
    else:
        from .index import configured_embedding

        try:
            encoder = configured_embedding()
            emb_detail = f"local {encoder.root}" if encoder else "keyword only"
            if live and encoder:
                encoder.encode(["MCS"])
                emb_ok = True
        except Exception as exc:
            emb_detail = f"Local embedding unavailable ({type(exc).__name__}). Check mcs-core[local] and mcs models list."
    checks.append(
        {
            "name": "embedding_service",
            "status": "ok" if emb_ok else "info",
            "detail": emb_detail,
        }
    )

    budget_detail = (
        "MCS_ALLOW_ESTIMATE enabled (UTF-8 byte estimation)"
        if settings.allow_estimate
        else "strict mode (pass RequestBudget(counter=...) in Python, or --allow-estimate / MCS_ALLOW_ESTIMATE=1)"
    )
    checks.append(
        {
            "name": "request_budget",
            "status": "ok" if settings.allow_estimate else "info",
            "detail": budget_detail,
        }
    )

    if live:
        if model_status != "ok":
            checks.append(
                {
                    "name": "live_llm",
                    "status": "error",
                    "detail": "cannot probe LLM without valid provider, model, and credentials",
                }
            )
        else:
            budget = RequestBudget(
                window=8192, working=8192, output=64, margin=256, total=8192, strict=False
            )
            try:
                backend = build_llm(
                    settings.provider,
                    settings.model,
                    api_key=settings.api_key,
                    base_url=settings.base_url,
                    auth_token=settings.auth_token,
                )
                with request_scope(budget):
                    reply = backend.chat([{"role": "user", "content": "Reply OK"}], [])
                tokens = (
                    reply.trace.token_usage.total_tokens
                    if reply.trace and reply.trace.token_usage
                    else None
                )
                checks.append(
                    {
                        "name": "live_llm",
                        "status": "ok",
                        "detail": f"connected (tokens={tokens}, reply={(reply.content or '').strip()[:40]!r})",
                    }
                )
            except Exception as exc:
                checks.append(
                    {
                        "name": "live_llm",
                        "status": "error",
                        "detail": f"{type(exc).__name__}: {exc}",
                    }
                )

    has_error = any(c["status"] == "error" for c in checks)
    return {"ok": not has_error, "checks": checks}


def format_doctor_report(report: dict) -> str:
    icons = {"ok": "[OK]  ", "warn": "[WARN]", "info": "[INFO]", "error": "[ERR] "}
    lines = ["MCS Doctor", "=========="]
    for item in report["checks"]:
        lines.append(f"{icons.get(item['status'], '[INFO]')} {item['name']}: {item['detail']}")
    lines.append("")
    lines.append("Status: OK" if report["ok"] else "Status: ISSUES FOUND")
    return "\n".join(lines)
