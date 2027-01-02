# CLI, Configuration & Onboarding Specification

## Purpose
Provide one consistent configuration model, diagnostic command, host-native installer, revision approval CLI, shared EN/ZH offline quickstart, and clean packaging extras.

## Requirements

### Requirement: Unified `mcs` CLI
- `mcs` (via `mcs_cli:main`) SHALL route:
  - `demo [--lang en|zh]`: deterministic offline quickstart (zero LLM calls).
  - `serve [--host] [--port] [--db] [--demo] [--lang en|zh] [--allow-estimate]`: local-only FastAPI Web UI.
  - `doctor [--db] [--live] [--json]`: environment, dependency, config, DB layout, embedding reachability (optional), and budget-mode checks. Live LLM ping MUST run only when `--live` is explicitly passed.
  - `revisions list|show|approve|reject|undo [--db] ...` (**experimental**): model-free human approval for pending revision proposals (`list`/`show` physically read-only).
  - `install-host --host claude|codex|both [--project] [--db] [--allow-learn] [--allow-revise] [--dry-run] [--uninstall]` (**experimental**): safe, idempotent MCP config + bundled Skill installer.
  - `query` / `evaluate`: routed to `mcs_agent.__main__.main`.
  - `ingest`, `plan`, `maintain`, `reindex`, `supplement`, `history`, `undo`, `review`, `source`, `replay`, `migrate`: routed to `mcs.__main__.main`.

### Requirement: Unified Environment & `.env` Resolution
- `mcs/core/config_env.py` (`resolve_settings`) SHALL load `.env` automatically (unless `MCS_NO_DOTENV=1`) without third-party dotenv packages.
- Primary env vars: `MCS_PROVIDER`, `MCS_MODEL`, `MCS_API_KEY`, `MCS_BASE_URL`, `MCS_AUTH_TOKEN`, `MCS_DB`, `MCS_ALLOW_ESTIMATE`, `MCS_EMBEDDING_URL`, `MCS_LLM_TIMEOUT` (LLM request timeout in seconds, default 600).
- Legacy env vars (`AGENT_LLM_*`, `DEEPSEEK_*`, `OPENAI_API_KEY`, `ANTHROPIC_*`, `MCS_LLM_*`, `MCS_CONFIG`) SHALL remain supported as fallbacks.

### Requirement: Shared EN/ZH Quickstart Story
- `mcs/core/quickstart.py` SHALL supply validated three-document stories for both `en` and `zh` with language-distinct document names (`*_en.txt` / `*_zh.txt`) so both stories can coexist in one `Graph` without triggering immutable-chunk conflicts.
- `mcs demo`, `mcs serve --demo`, and `examples/quickstart.py` SHALL share this single source of truth.

### Requirement: Packaging Extras & Wheel Hygiene
- `pyproject.toml` (`mcs-core==0.3.0`, `requires-python = ">=3.10"`) SHALL declare:
  - Core deps: `openai>=1.0,<2.0`, `jieba>=0.42`, `ujson>=5.0`, `tiktoken>=0.7`.
  - `agent`: `fastapi>=0.110`, `uvicorn>=0.27`, `pydantic>=2`, `pyyaml>=6`.
  - `mcp`: `mcp>=1.0,<2.0`, `pyyaml>=6` (pinned `<2.0` for `mcp.server.fastmcp` compatibility).
  - `claude`: `anthropic>=0.40,<1.0`.
  - `vector`: `numpy>=1.24`.
  - `local`: `numpy>=1.24`, `onnxruntime>=1.18`, `tokenizers>=0.23.3,<1`, `filelock>=0.13`.
  - `bench`: `numpy>=1.24`, `pyarrow>=18`, `nltk>=3.9`.
  - `yaml`: `pyyaml>=6`.
  - `dev`: `pytest>=7.0`, `pytest-asyncio>=0.21`, `ruff>=0.1`, `httpx>=0.27`, `filelock>=0.13`.
- `[tool.pytest.ini_options]` SHALL include `pythonpath = ["."]` so bare `pytest` resolves repo-root packages (`tests`, `bench`).
- Built wheels SHALL ship `mcs`, `mcs_agent` (including `static/**`), `mcs_mcp` (including `skills/**`), and `mcs_cli.py`, excluding `tests/`, `examples/`, and `bench/`.
