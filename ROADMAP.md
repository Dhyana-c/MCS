# MCS Roadmap

## Released in `0.2.0`
- Unified native `Graph` core (entities, facts, immutable events, versioned source evidence).
- Strictly unidirectional package layout (`mcs_mcp -> mcs_agent -> mcs`) enforced by AST tests.
- Unified `MCS_*` environment configuration, `.env` loading, `mcs doctor`, and `mcs serve`.
- Shared five-minute quickstart story across offline demo, Python examples, and the four-panel Web UI (Import / Chat / Graph Explorer / Execution Trace).
- Read-only legacy database migration (`mcs migrate`) with WAL-aware SHA-256 verification and resumable checkpoints.
- Multi-OS / Python 3.10–3.13 CI matrix and clean-wheel smoke tests.

## Next Priorities
1. **Independent evaluation**. Extend the [completed full MultiHop-RAG evaluation](bench/multihop_rag/reports/full_v3_20261220.md) to independent corpora, a default-profile control and answer-level verification.
2. **Strong non-graph baseline & ablations**: Compare `BM25 + vector + source-readback Agent` (same model and token budget) against native `Graph`, and ablate directional compression vs. uncompressed hubs and fact nodes vs. flat triples.
3. **Latency & token efficiency**: Fast/slow routing to cut simple-query latency and average tokens per query well below ~70K.
4. **Conversational memory improvements**: Root-cause and fix historical LoCoMo gaps (multi-hop, temporal anchoring, state updates).
5. **Document lifecycle**: Versioned support in `bulk.py`, plus explicit document deprecation / retraction workflows.
6. **Live validation of experimental features**: Complete interactive Claude Code / Codex acceptance for `--host-native` MCP and `mcs revisions`, re-run online multi-hop QA after directional compression / `repartition`, and evaluate `auto_revise` false-positive rates on natural questions.
