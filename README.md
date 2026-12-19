# MCS — Maximum-Context Subgraph

**English** · [简体中文](README.zh-CN.md) · [Docs](docs/INDEX.md) · [Roadmap](ROADMAP.md) · [Security](SECURITY.md)

**An LLM-native memory engine for exploring growing knowledge graphs within a bounded context window.**

MCS treats the LLM context window as finite working memory and stores long-term knowledge as a single SQLite-backed native `Graph` of **entities, facts, immutable events, and source evidence**. Instead of blindly dumping top-k chunks, the agent navigates local neighborhoods, switches focus, reads back exact source spans, and delivers cited answers.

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

For a package-only install once 0.2.0 is available on PyPI, use `python -m pip install "mcs-core[agent]>=0.2.0"`. The 0.1.x releases use the legacy storage format.

Optional extras: [vector] (numpy for local BGE-M3), [claude], [yaml], [mcp], [dev]

> Local vector search (BGE-M3 at `127.0.0.1:11345`) is **optional**. First-time setup only needs one tool-calling LLM (or zero keys for offline demo mode).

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

## MCP Server (Claude Desktop / Clients)

Install `pip install "mcs-core[mcp]"`, copy [mcs.example.yaml](mcs.example.yaml) to `mcs.yaml`, and add:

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

Exposes `query(query)` and `ingest(text, work_id=None)` over stdio. See [docs/mcp-server.md](docs/mcp-server.md).

## Benchmarks (Calibrated Disclosures)

Latest MultiHop-RAG document-level retrieval evaluation ([focus609 report](bench/multihop_rag/reports/focus609.md), [comparison](bench/multihop_rag/reports/retrieval_comparison_20261219.md)):

| Metric | Prior retry + USED | Prior retry + Evidence rerank | Focus readback + Evidence rerank |
|---|---:|---:|---:|
| Hit@10 | 100.00% | 100.00% | **100.00%** |
| Recall@10 | 87.28% | 90.88% | **91.62%** |
| All Hit@10 (all gold docs in top 10) | 68.05% (115/169) | 75.74% (128/169) | **76.92% (130/169)** |
| MRR@10 | 94.98% | 94.87% | 93.21% |
| Verified cited docs all-hit | 36.69% (62/169) | 36.69% (62/169) | **46.75% (79/169)** |
| Gold evidence sentence recall | 47.93% | 47.93% | **56.66%** |
| Cited doc precision (avg over cited Qs) | 82.98% | 82.98% | 74.97% |

Please read these numbers with full context:
- **Sample & scope**: 609 articles, 200 sampled queries (`seed=42`). Ranking metrics cover the **169 answerable queries**; the 31 unanswerable queries are tracked separately.
- **Not end-to-end accuracy**: These are **document-level retrieval and citation metrics**, not a claim of 100% answer accuracy. In the matched historical run, separate model-graded accuracy was 144/200 (72.00%).
- **Reranking & stack**: Evidence reranking runs **after** chat over the observed candidate set. Model: `DeepSeek-V4.1-Flash-1017` (thinking disabled) with local `BGE-M3`.
- **Revision note**: These measurements were captured **prior to the `47c2169` native `Graph` unification**; offline ranking regression is verified, and a fresh live re-run on `0.2.0` is tracked in [ROADMAP.md](ROADMAP.md).
- **Cost & latency** (200-query first pass): **70,019 tokens/query average** (multi-turn cumulative), **p50 39.45s / p95 62.98s**.

## Related Product & Documentation

- Personal memory application (fragments / consolidation / diary / recall / dashboard): separate repo **[mcs-mem](https://github.com/Dhyana-c/mcs-mem)** (depends on `mcs-core`).
- Full documentation: [docs/INDEX.md](docs/INDEX.md) · [Concepts](docs/concepts.md) · [Architecture](docs/architecture.md) · [Graph Model](docs/graph.md) · [Retrieval & Context](docs/retrieval.md) · [Provenance](docs/provenance.md) · [API Reference](docs/api-reference.md) · [Configuration](docs/configuration.md) · [Migration](docs/migration.md) · [Evaluation](docs/evaluation.md) · [Known Issues](docs/known-issues.md).
- Contributing & license: [CONTRIBUTING.md](CONTRIBUTING.md) · [MIT License](LICENSE).
