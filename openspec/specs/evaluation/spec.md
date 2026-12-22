# Evaluation & CI Specification

## Purpose
Keep benchmark code and tests cleanly isolated from core library tests, enforce transparent metric disclosures, and maintain cross-platform CI gates.

## Requirements

### Requirement: Test & Benchmark Isolation
- Core tests live in `tests/` (`pytest -q`).
- Benchmark scaffold and dataset tests live in `bench/tests/` (`pytest bench/tests -q`) and SHALL NOT be bundled into PyPI wheels.
- Unimplemented benchmark proposals (such as `openspec/changes/archive/2026-07-18-longmemeval-bench/`) belong in archives rather than active specs; `bench/longmemeval/` holds data files only.
- Retired pre-unification June–July 2026 MultiHop-RAG reports live in Git history only; `bench/multihop_rag/reports/` retains current unified-kernel reports.

### Requirement: Calibrated Benchmark Disclosures
- Public benchmark claims (such as MultiHop-RAG numbers in `README.md`, `README.zh-CN.md`, and `docs/evaluation.md`) MUST preserve exact scope disclosures from raw reports under `bench/multihop_rag/reports/` (primarily `full_v3_20261220.md`):
  - Full official dataset (2,556 total questions, 609 articles, 2,255 answerable scored by official `retrieval_evaluate.py`, 1,975 unseen excluding 300 dev queries).
  - Separate reporting of actual readback excerpts (`Hits@10 = 94.81%`) vs. fixed stored chunks (`Hits@10 = 93.04%`), noting `MRR@10` / `MAP@10` gaps relative to leaderboard references.
  - Explicit disclosure of `V3` English query profile (`bench/multihop_rag/profiles/english_v3.json`), model/embedding stack (`DeepSeek-V4.1-Flash-1017` thinking disabled + local `BGE-M3` + `50K` window), avg tokens (`87,115`/q), and concurrency/latency (`P50 = 41.78s`).
  - Retrieval scores MUST NOT be presented as end-to-end semantic answer accuracy.
  - Unverified areas remain explicitly disclosed: default-profile control, answer-level verification, independent corpora, strong non-graph baseline (`BM25 + vector + source readback Agent`), post-compression/repartition online QA, and LoCoMo follow-up.

### Requirement: Cross-Platform CI Gate
- `.github/workflows/ci.yml` SHALL run on push and PR to `main` across `ubuntu-latest` and `windows-latest` × Python `3.10`, `3.11`, `3.12`, `3.13`:
  - `ruff check mcs mcs_agent mcs_mcp tests bench/tests mcs_cli.py`
  - `python -m pytest -q`
  - `python -m pytest bench/tests -q`
  - Offline examples (`examples/quickstart.py`, `examples/basic_usage.py`, `examples/wiki_example.py` with `MCS_LLM_MODE=mock`).
- A separate `wheel-smoke` job SHALL build the wheel/sdist, install the wheel into a fresh virtualenv outside the repo directory, run `mcs demo`, `mcs demo --lang zh`, `mcs doctor`, and exercise the demo Web API routes.
