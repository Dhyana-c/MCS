# MCS — Maximum-Context Subgraph

**English** · [简体中文](README.zh-CN.md) · [Docs](docs/INDEX.md) · [Roadmap](ROADMAP.md) · [Security](SECURITY.md)

**An LLM-native memory engine for exploring growing knowledge graphs within a bounded context window.**

Alice was on loan to Marketing while her official position stayed in R&D. Can your agent explain both facts and show the records behind them? MCS stores entities, facts, events and source evidence in SQLite. An agent can follow links, change focus and check the original text before citing it.

**Try the demo without an API key.** Run these commands in a Python 3.10+ virtual environment and open [the local demo](http://127.0.0.1:8000).

~~~bash
python -m pip install "mcs-core[agent]==0.2.1"
mcs serve --demo
~~~

The offline demo uses scripted answers. Explore the graph, sources and trace. To ask your own questions or import documents, [connect a model](#3-run-with-a-real-model). Model calls may incur charges. Keep the unauthenticated server on localhost.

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


Optional extras include `[local]` for in-process BGE-M3, `[vector]` for HTTP embeddings, `[claude]`, `[yaml]`, `[mcp]` and `[dev]`.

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

- **Host-native keyless mode (Experimental — Claude Code / Codex)** — no extra MCS API key required; the host model drives shared native tools directly (`--allow-learn` enables four-stage incremental ingest, `--allow-revise` writes `pending` proposals reviewed via `mcs revisions approve/reject`). Automated unit and stdio tests pass; live interactive Claude Code / Codex acceptance testing is still pending.

```bash
mcs install-host --host claude --dry-run
mcs install-host --host claude   # default read-only, DB outside Git under ~/.mcs/projects/<hash>/memory.db
```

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
| Bounded focus query loop & `read_source` / `restore` | Core | Full MultiHop-RAG `V3` retrieval evaluated (2,556 questions); default-profile control, answer accuracy & independent corpora still pending |
| Host-native keyless MCP (`--host-native`, `learn`, `revise`, `mcs install-host`, `mcs revisions`) | **Experimental** | Unit + offline subprocess stdio tests pass; live interactive Claude Code / Codex sessions not yet verified |
| Directional compression (`auto_split` / `maintain`) & `repartition` | **Experimental** | Structural reachability, SHA-256 & offline capacity verified; online multi-hop QA after compression/repartition not yet re-run |
| Source-backed `auto_revise` / LLM `review()` | **Experimental** | Off by default; fault-injection and undo tested on small fixtures, not evaluated at scale |
| Optional one-hop vectors (`--vectors`) & `generalize` | Optional / **Experimental** | `generalize` excluded from default Agent/MCP tools |
| Web UI (`mcs serve`) | Local preview | Unauthenticated, localhost-only (`127.0.0.1`) |
| Multi-`universe` / cross-`universe` | Not implemented | Project isolation uses separate `--db` files; hidden/rejected in shared tools |

See [docs/known-issues.md](docs/known-issues.md) for full details and open limitations.

## MultiHop-RAG evaluation

We evaluated all 2,556 questions on the 609-article MultiHop-RAG corpus with DeepSeek-V4.1-Flash-1017 (thinking disabled), local BGE-M3 and the published [V3 English query configuration](bench/multihop_rag/profiles/english_v3.json). Retrieval scores use the official evidence-text matching script over the 2,255 answerable questions.

| Official metric | Actual readback excerpts | Associated stored chunks |
|---|---:|---:|
| Hits@10 | 94.81% | 93.04% |
| Hits@4 | 89.58% | 80.84% |
| MAP@10 | 36.39% | 31.63% |
| MRR@10 | 67.45% | 61.38% |
| Evidence sentence recall (additional metric) | 64.38% | 60.49% |

Among 1,975 answerable questions outside the earlier 300-question development run, Hits@10 was 94.48% for readback excerpts and 92.56% for associated stored chunks. Excerpts can span chunk boundaries. The tested configuration includes additional source-verification instructions. The scores measure evidence retrieval.

Across all questions, average cumulative input plus output was 87,115 tokens per query. Median latency was 41.78 seconds and p95 was 82.10 seconds at 16-way concurrency. See the [full experiment and reproduction instructions](bench/multihop_rag/reports/full_v3_20261220.md), [earlier graph rebuild](bench/multihop_rag/reports/rebuild609_20261220.md), and [capacity evaluation](bench/stress/report_20261220.md).

## Related Product & Documentation

- Personal memory application (fragments / consolidation / diary / recall / dashboard): separate repo **[mcs-mem](https://github.com/Dhyana-c/mcs-mem)** (depends on `mcs-core`).
- Full documentation: [docs/INDEX.md](docs/INDEX.md) · [Concepts](docs/concepts.md) · [Architecture](docs/architecture.md) · [Graph Model](docs/graph.md) · [Retrieval & Context](docs/retrieval.md) · [Provenance](docs/provenance.md) · [API Reference](docs/api-reference.md) · [Configuration](docs/configuration.md) · [Migration](docs/migration.md) · [Evaluation](docs/evaluation.md) · [Known Issues](docs/known-issues.md).
- Contributing & license: [CONTRIBUTING.md](CONTRIBUTING.md) · [MIT License](LICENSE).
