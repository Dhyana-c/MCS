# Evaluation & CI Specification (v0.2.1)

## Purpose
Keep benchmark code and tests cleanly isolated from core library tests, enforce transparent metric disclosures, and maintain cross-platform CI gates.

## Requirements

### Requirement: Test & Benchmark Isolation
- Core tests live in `tests/` (`pytest -q`).
- Benchmark scaffold and dataset tests live in `bench/tests/` (`pytest bench/tests -q`) and SHALL NOT be bundled into PyPI wheels.
- Unimplemented benchmark proposals (such as `openspec/changes/archive/2026-07-18-longmemeval-bench/`) belong in archives rather than active specs; `bench/longmemeval/` currently holds data files only.

### Requirement: Calibrated Benchmark Disclosures
- Public benchmark claims (such as MultiHop-RAG numbers in `README.md`, `README.zh-CN.md`, and `docs/evaluation.md`) MUST preserve exact scope disclosures from raw reports under `bench/multihop_rag/reports/`:
  - Corpus size (609 docs), sampled questions (200, seed 42), answerable subset used for ranking metrics (169).
  - Document-level retrieval metrics include post-answer reranking; `Hit@10` / `Recall@10` MUST NOT be presented as end-to-end answer accuracy.
  - Note historical code commit provenance (pre-`47c2169`), model/embedding stack, average token usage, and latency.

### Requirement: Cross-Platform CI Gate
- `.github/workflows/ci.yml` SHALL run on push and PR to `main` across `ubuntu-latest` and `windows-latest` × Python `3.10`, `3.11`, `3.12`, `3.13`:
  - `ruff check mcs mcs_agent mcs_mcp tests bench/tests mcs_cli.py`
  - `python -m pytest -q`
  - `python -m pytest bench/tests -q`
  - Offline examples (`examples/quickstart.py`, `examples/basic_usage.py`, `examples/wiki_example.py` with `MCS_LLM_MODE=mock`).
- A separate `wheel-smoke` job SHALL build the wheel/sdist, install the wheel into a fresh virtualenv outside the repo directory, run `mcs demo`, `mcs demo --lang zh`, `mcs doctor`, and exercise the demo Web API routes.
