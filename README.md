# MCS — Maximum-Context Subgraph

**English** · [简体中文](README.zh-CN.md) · [Docs](docs/INDEX.md) · [Roadmap](ROADMAP.md) · [Security](SECURITY.md)

**An LLM-native memory engine for exploring growing knowledge graphs within a bounded context window.**

Alice was on loan to Marketing while her official position stayed in R&D. Can your agent explain both facts and show the records behind them? MCS stores entities, facts, events and source evidence in SQLite. An agent can follow links, change focus and check the original text before citing it.

**Try the demo without an API key.** Run these commands in a Python 3.10+ virtual environment and open [the local demo](http://127.0.0.1:8000).

~~~bash
python -m pip install "mcs-core[agent]==0.3.3"
mcs serve --demo
~~~

The offline demo uses scripted answers. Explore the graph, sources and trace. To ask your own questions or import documents, [connect a model](#3-run-with-a-real-model). Model calls may incur charges. Keep the unauthenticated server on localhost.

**Give Claude Code or Codex a project memory — also without an API key.**

~~~bash
python -m pip install "mcs-core[mcp]"
mcs install-host --host claude   # or --host codex
~~~

This registers read-only `search` / `read_source` tools plus session hooks that brief the model on earlier notes and save each final answer locally. No model key, no vector service, no config file. Details: [MCP Server](#mcp-server-claude-code--codex--clients).

> **Upgrading from `0.1.x`?** `0.2.0` unifies the engine onto the single native `Graph` core (legacy plugin pipelines and `SQLiteStore` were removed). Legacy plugin databases can be rebuilt read-only via `mcs migrate --allow-estimate --source OLD.db --target NEW.db`. See [Migration Guide](docs/migration.md).

## Architecture

```mermaid
flowchart LR
    A[Raw Documents] --> B[LLM Extraction & Grounding]
    B --> C[(Native Graph Store)]
    C --> D[Entities & Facts]
    C --> E[Immutable Events]
    C --> F[Source Evidence & Versions]
    G[User Question] --> H[Focus & Budget Loop]
    H --> I[Bounded Neighborhood Read]
    I --> J[Exact Source Readback]
    J --> K{Evidence sufficient?}
    K -->|No| H
    K -->|Yes| L[Cited Answer + Trace]
    D --> I
    E --> I
    F --> J
```

## Five-Minute Quickstart

Every entry point shares the exact same three-document story (*Alice joined Starlight Tech in 2022 under R&D; R&D oversees the Platform Group led by Bob; in March 2025 Alice was seconded to Marketing while keeping her R&D headcount*), plus an unanswerable check (*Bob's join date and salary*).

### 1. Install

From a checkout of this repository, run the following commands to use the same version as this README. The example scripts and configuration templates are in the checkout.

```bash
git clone https://github.com/Dhyana-c/MCS.git
cd MCS
python -m pip install ".[agent]"
```


Optional extras include `[local]` for in-process BGE-M3, `[vector]` for HTTP embeddings, `[claude]`, `[yaml]`, `[mcp]` and `[dev]`. Vectors are optional everywhere: the core package needs no `numpy` or embedding service, every default command searches by keyword (BM25), and an enabled but unreachable vector service never blocks a build.

For CPU vector search, run `python -m pip install ".[local]"` and `mcs demo --embedding local`. First use downloads about 558 MiB of verified weights and tokenizer files. To prefetch, run `mcs models pull bge-m3`. Set `MCS_EMBEDDING=local` for the CLI, Web, MCP or `Memory.from_env()`. Set `MCS_OFFLINE=1` to disable model downloads. Existing HTTP users can keep `--vectors`. If you switch weights, run `mcs reindex --db memory.db --embedding local` to rebuild vectors without re-ingesting documents.

### 2. Try Offline (No API Key)

```bash
# CLI: deterministic grounded ingestion + search + timeline + path
mcs demo
mcs demo --lang zh

# Web UI: full 4-panel dashboard (Import / Chat / Graph Explorer / Execution Trace)
mcs serve --demo
# Open http://127.0.0.1:8000
```

The offline demo uses scripted answers to the sample questions. Use live mode to import your own documents or ask arbitrary questions. The server is intended for local use and has no authentication. Keep it on localhost.

### 3. Run With a Real Model

Copy `.env.example` to `.env` (git-ignored) and fill in the minimal unified configuration:

```env
MCS_PROVIDER=deepseek
MCS_MODEL=deepseek-v4-flash
MCS_API_KEY=sk-your-key
MCS_BASE_URL=https://api.deepseek.com
MCS_DB=./memory.db
MCS_ALLOW_ESTIMATE=1
```

Verify your environment (offline by default; add `--live` to send a tiny connectivity ping):

```bash
mcs doctor
python examples/quickstart.py --real
```

Start the Web UI backed by your own database and model:

```bash
mcs serve
```

Or use Python directly:

```python
from mcs import Graph, RequestBudget
from mcs_agent import create_agent

budget = RequestBudget(strict=False)  # Production: pass counter=<provider_counter>
agent = create_agent(
    "memory.db",
    provider="deepseek",
    model="deepseek-v4-flash",
    api_key="sk-your-key",
    budget=budget,
    evidence_guidance=True,
)
try:
    agent.memory.ingest_document(
        "Alice joined Starlight Tech in 2022, and her official headcount belongs to the R&D Department.",
        "hr_record.txt",
    )
    print(agent.chat("Which department holds Alice's official headcount?"))
finally:
    agent.memory.shutdown()
```

> `RequestBudget` defaults to `strict=True` (requiring a trusted `counter(payload) -> int` callable). Local CLI/trials explicitly opt in to UTF-8 byte estimation via `--allow-estimate` or `MCS_ALLOW_ESTIMATE=1`.

## Why MCS?

- **Bounded Context by Design**: Each turn expands one complete node and its visible outgoing neighborhood under an explicit `RequestBudget`, refusing oversized requests instead of silently truncating facts.
- **Directional Compression**: Hot hubs can be compacted via verified alternate paths (`fact_entities` stays intact while `adjacency` drops redundant outgoing arcs). Events are never compacted.
- **Attention & Reversible Forgetting**: Query-local focus state (`focus_id`, `pending`, `conclude`, `restore`) drops stale working text while keeping verifiable `R#` handles to bring exact source passages back.
- **Grounded Provenance & Revisions**: Names, propositions, and dated events must locate verbatim spans in versioned sources. Source-backed corrections run through independent review (`auto_revise=True`, off by default) and support `undo`.

## MCP Server (Claude Code / Codex / Clients)

Install `pip install "mcs-core[mcp]"`. Two explicit stdio modes are available:

- **Host-native keyless mode (Preview — Claude Code / Codex)** — no extra MCS API key required; the host model drives shared native tools directly (`--allow-learn` enables four-stage incremental ingest, `--allow-revise` writes `pending` proposals reviewed via `mcs revisions approve/reject`). The default `core` tool tier exposes `search`, `read_source` and `restore` — the tools behind more than 90% of calls and nearly all adopted evidence in the frozen evaluations; pass `--tools full` to also expose `associate`, `reason`, `timeline`, `events_for` and `recall`. Automated unit and stdio subprocess tests pass; live interactive Claude Code / Codex acceptance testing is still pending.

```bash
mcs install-host --host claude --dry-run
mcs install-host --host claude   # default read-only, DB outside Git under ~/.mcs/projects/<hash>/memory.db
mcs install-host --host claude --tools full   # expose every native read tool
```

`mcs install-host` needs no API key, model or vector service. It also writes two zero-LLM session hooks: a `SessionStart` briefing of the project memory and a `Stop` hook that saves each final answer as a dated note (secrets masked, filed under its session — a resumed or compacted session sees its own notes first). Use `--no-capture` to keep only the briefing, `--no-hooks` for none, or `--recall` to also inject the notes related to each prompt. Hooks fail open — any error exits silently — and uninstall removes only the entries MCS wrote.

- **Legacy YAML mode (`query` / `ingest`)** — copy [mcs.example.yaml](mcs.example.yaml) to `mcs.yaml` and add:

```json
{
  "mcpServers": {
    "mcs": {
      "command": "mcs-mcp",
      "args": ["--config", "/absolute/path/to/mcs.yaml", "--allow-estimate"],
      "env": {
        "DEEPSEEK_API_KEY": "sk-your-key"
      }
    }
  }
}
```

See [docs/mcp-server.md](docs/mcp-server.md) for flags, `mcs revisions` approval commands, and known limits.

## Feature Maturity

| Capability | Status | Verification Notes |
|---|---|---|
| Native `Graph` storage, evidence coordinates, offline demo | Core | Covered by automated tests and offline smoke runs |
| Bounded focus query loop, `read_source` / `restore`, `state` mode & complementary rerank | Core | Full `v0.3.0` evaluations completed on MultiHop-RAG (`2,556Q`), LoCoMo (`1,986Q`), and BEAM `100K/500K` (`1,100Q`) |
| Derived memory layers (catalog, `FrameStack`, checkpoints `final`, hub summaries, standing user rules) | Core | Exercised across all `1,986Q` LoCoMo and `1,100Q` BEAM `100K/500K` runs |
| Directional compression (`auto_split` / `maintain`) & `repartition` | Core | Used in full LoCoMo, BEAM `100K/500K`, and 609-doc stress builds (zero broken reachability, SHA-256 verified); isolated compression-on/off QA ablation pending |
| Human-reviewed revisions CLI (`mcs revisions list/show/approve/reject/undo`) | Core | Unit-tested and exercised on copied BEAM `100K` DBs with exact table-level verification |
| Host-native keyless MCP (`--host-native`, `learn`, `revise`, `mcs install-host`, `mcs-memory` Skill) | **Preview** | Unit + offline subprocess stdio tests pass; live interactive Claude Code / Codex sessions not yet verified |
| Autonomous `auto_revise` / LLM `review()` | **Experimental** | Off by default; fault-injection and undo tested on small fixtures, not proven at scale |
| Optional one-hop vectors (`--vectors` / `[local]`) & `generalize` | Optional / **Experimental** | `generalize` excluded from default Agent/MCP tools |
| Web UI (`mcs serve`) | Local preview | Unauthenticated, localhost-only (`127.0.0.1`) |
| Multi-`universe` / cross-`universe` | Not implemented | Project isolation uses separate `--db` files; hidden/rejected in shared tools |

See [docs/known-issues.md](docs/known-issues.md) for full details and open limitations.

## Frozen `v0.3.0` Benchmark Results

All frozen runs use `mcs-core==0.3.0` (`DeepSeek-V4.1-Flash-1017`, local `BGE-M3`, `metacognition_mode="state"`, `50K` retrieval window, default prompts — no `english_v3.json` override).

| Benchmark | Scale | Key Result | Avg QA Tokens | Report |
|---|---|---|---:|---|
| **MultiHop-RAG** | 609 docs / `2,556Q` (`2,255` valid + `301` null) | Excerpts: `Hits@10 93.79%`, `MRR@10 76.67%`, `MAP@10 41.43%` · Chunks: `Hits@10 93.08%`, `MRR@10 70.48%` · Null refusal/correction: `81.40%` | `54,667` (`-37.2%` vs `v3`) | [report](bench/multihop_rag/reports/full_v030_state_20261228.md) |
| **LoCoMo** | 10 convs / `1,986Q` (`1,540` non-adv + `446` adv) | All: `87.76%` strict · Non-adv: `84.35%` strict / `90.19%` binary (`mem0` prompt) · Adv: `99.55%` strict (`87.89%` refusal/correction behavior) | `42,813` | [report](bench/locomo/reports/full-official-v030-state-1540-20261228.md) |
| **BEAM 100K** | 20 convs / `400Q` | `79.62%` rubric avg (`ordering` aux `10.04%`, `preference_following >96%`) | `72,349` | [report](bench/beam/reports/beam-100k-500k-20261229.en.md) |
| **BEAM 500K** | 35 convs / `700Q` | `77.89%` rubric avg (`ordering` aux `8.54%`, `contradiction 82.86%`, `summarization 70.80%`) | `70,530` (`-2.5%` vs 100K) | [report](bench/beam/reports/beam-100k-500k-20261229.en.md) |

Caveats: semantic judges use `DeepSeek-V4.1-Flash-1017` (same model family as the answerer), dynamic readback excerpts (up to 4,000 chars) are not strictly identical in granularity to fixed chunks, and `BEAM 1M/10M` are not yet completed. Earlier `V3` (`full_v3_20261220.md`, `Hits@10 94.81% / 87,115 tok`) and stress reports ([report_20261220.md](bench/stress/report_20261220.md)) remain archived for comparison.

## How to Contribute

Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [ROADMAP.md](ROADMAP.md). New contributors can browse [`good first issue`](https://github.com/Dhyana-c/MCS/labels/good%20first%20issue) or open an issue for bugs, host-integration feedback (Claude Code / Codex), or documentation fixes.

## Related Product & Documentation

- Personal memory application (fragments / consolidation / diary / recall / dashboard): separate repo **[mcs-mem](https://github.com/Dhyana-c/mcs-mem)** (depends on `mcs-core`).
- Full documentation: [docs/INDEX.md](docs/INDEX.md) · [Concepts](docs/concepts.md) · [Architecture](docs/architecture.md) · [Graph Model](docs/graph.md) · [Retrieval & Context](docs/retrieval.md) · [Provenance](docs/provenance.md) · [API Reference](docs/api-reference.md) · [Configuration](docs/configuration.md) · [Troubleshooting](docs/troubleshooting.md) · [Migration](docs/migration.md) · [Evaluation](docs/evaluation.md) · [Known Issues](docs/known-issues.md).
- Contributing & license: [CONTRIBUTING.md](CONTRIBUTING.md) · [MIT License](LICENSE).
