# MCS Roadmap

## Shipped (`0.2.0` – `0.3.3`)

- **Core engine (`0.2.0`)**: Unified native `Graph` core (entities, facts, immutable events, versioned source evidence), strict `mcs_mcp -> mcs_agent -> mcs` boundaries, unified `MCS_*` config, offline demo, Web UI, `mcs migrate`, and multi-OS CI with wheel smoke tests.
- **Frozen `v0.3.0` evaluations (5,642 questions)**:
  - [MultiHop-RAG (`2,556Q`)](bench/multihop_rag/reports/full_v030_state_20261228.md): excerpt `Hits@10 93.79%`, `MRR@10 76.67%`, null refusal/correction `81.40%`.
  - [LoCoMo (`1,986Q`)](bench/locomo/reports/full-official-v030-state-1540-20261228.md): `87.76%` strict (`84.35%` non-adv strict / `90.19%` binary, `99.55%` adv).
  - [BEAM `100K/500K` (`1,100Q`)](bench/beam/reports/beam-100k-500k-20261229.md): `79.62%` / `77.89%`.
- **Reliability & safety (`0.3.2`)**: Default BM25 keyword search (exact alias/name channels, optional dense vectors in `hybrid` mode), event time precision fixes, segment provenance and `FrameStack` fixes, structured `fit_final_payload()` trimming, judge hardening, and opt-in `wide_final_review=False` default.
- **Zero-LLM host workflow (`0.3.3`)**: `mcs-hook` session hooks (`SessionStart` briefing, `Stop` redacted raw capture tagged by `session:<id>`, opt-in `--recall`), `core`/`full` host-native MCP tool tiers, structured `search.state`, `Memory.open` zero-LLM helpers, `AgentAnswer`, `llms.txt`, and bare-install verification without `numpy`.

## Next Priorities

1. **Live host acceptance (Claude Code / Codex)**: Verify `mcs install-host`, `.claude/settings.local.json` and `.codex/hooks.json` (especially Windows PowerShell/cmd shell behavior), `SessionStart` / `Stop` capture, and `mcs revisions` end to end in interactive host sessions.
2. **Strong non-graph baselines & independent judging**: Add same-budget `BM25 + vector + readback` controls, heterogeneous judges / multi-sample checks (reducing single-run variance), and complete `BEAM 1M / 10M` evaluations.
3. **Temporal & ordering quality (`v0.4`)**: Improve `event_ordering` (currently the clearest weak spot on BEAM `100K/500K`) and conversational multi-hop / state-update consistency without inflating per-query tokens.
4. **Document lifecycle**: Add versioned `bulk.py` ingest and explicit note/document delete or retract workflows (including hook-captured notes).
5. **Latency & token efficiency**: Lower average tokens per query and cut redundant cross-turn re-reads while keeping verbatim citation accuracy.
6. **Optional vector & index scale**: Explore persistent FTS5 / inverted-index keyword search (CJK + English) alongside optional `[local]` / HTTP embeddings.
