# Contributing Guide

Thank you for contributing to MCS!

## Development Setup

```bash
git clone https://github.com/Dhyana-c/MCS.git
cd MCS

python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux

python -m pip install -e ".[dev,agent,yaml,mcp,vector,bench]"
```

## Verify Locally

```bash
ruff check mcs mcs_agent mcs_mcp tests bench/tests mcs_cli.py
pytest -q                       # Core library tests
pytest bench/tests -q           # Benchmark scaffold tests
mcs demo                        # Offline sample story
python examples/quickstart.py   # Offline Python quickstart
```

## Architecture & Coding Rules

- Keep package dependencies strictly unidirectional: `mcs_mcp -> mcs_agent -> mcs`. Do not import `mcs_agent`, `mcs_mcp`, or `bench` inside `mcs/`.
- Place all imports at the top of each Python file (grouped: stdlib, third-party, local).
- Keep public documentation synchronized with behavior changes; see [docs/INDEX.md](docs/INDEX.md) and [CLAUDE.md](CLAUDE.md).
- Keep PRs focused, include regression tests for bug fixes, and never commit API keys, `.env`, or local databases.

## Commit Style

```text
<type>: <short summary>
```

Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`.
