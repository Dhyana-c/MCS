# Web UI & HTTP API Specification

## Purpose
Define the local-only FastAPI backend contract, backward-compatible `/chat` route, offline demo agent, and built-in four-panel Web dashboard.

## Requirements

### Requirement: HTTP Routes & Compatibility Contract
- `mcs_agent/app.py` (`create_app`) SHALL serve (unauthenticated, **localhost-only `127.0.0.1`**, not intended for public or multi-user deployment):
  - `GET /health`
  - `GET /meta` (runtime mode, sample questions)
  - `POST /chat` returning exact `{"reply": "..."}` (`ChatResponse`) for downstream compatibility (trace details are exposed separately, never injected into `/chat`).
  - `GET /trace/latest` (serialized `ChatTrace` of the most recent query via `_attach_trace_hook`).
  - `POST /ingest` (`IngestRequest`: `title`, `text`, optional `work_id`).
  - `POST /demo/load` (`DemoLoadRequest`: `lang` in `"en"`/`"zh"`).
  - `GET /graph/expand` (optional `node_id`).
  - `GET /events`
  - `GET /source` (`node_id`, `scope`, `limit`).
  - Static mount `/` serving `mcs_agent/static/index.html`.

### Requirement: Zero-Key Demo Mode & Unified Env Boot
- `build_demo_agent(db_path=":memory:", lang="en")` SHALL run offline with zero API keys, loading the shared quickstart story with `RequestBudget(strict=False)` and scripted tool calls (`search`, `timeline`) matching the `focus.py` working-memory prompt.
- `build_agent_from_env()` SHALL boot from unified `MCS_*` env vars (no YAML required) while preserving compatibility with `MCS_CONFIG` + `AGENT_LLM_*`.

### Requirement: Four-Panel Built-In Web UI
- `mcs_agent/static/index.html` SHALL remain zero-build and expose four panels:
  1. Import (paste text, client-side TXT/MD upload, Load EN/ZH sample, events & source preview).
  2. Memory Chat (with sample question chips).
  3. Graph Explorer (via `/graph/expand`).
  4. Execution Trace (via `/trace/latest`, showing tool calls, latency, and token usage).
- Dynamic strings MUST be rendered via `textContent` (no unsanitized HTML injection).
