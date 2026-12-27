# MCS examples

For the [system design walkthrough](../docs/system-design.md), run
`python -m examples.inspect_memory` from the repository root. This offline
example uses a supplied extraction and an in-memory graph. It prints the
links, event, original quote and result of importing the same source twice.

The following two demos support model configuration. Both default to **mock mode** (no API key, no
network); switch to **real mode** by setting environment variables —
either inline or via a `.env` file at the project root.

## Quick start

### Option A — `.env` at project root (recommended for repeated runs)

Copy the template and fill in your DeepSeek key:

```bash
cp .env.example .env
# edit .env to set:
#   DEEPSEEK_API_KEY=sk-...
#   DEEPSEEK_MODEL=deepseek-chat  (or another model id)
#   MCS_LLM_MODE=real
```

Then just:

```bash
python examples/basic_usage.py
python examples/wiki_example.py
```

`.env` is `.gitignore`'d so the key never reaches git.

### Option B — inline env vars (one-off)

```bash
MCS_LLM_MODE=real DEEPSEEK_API_KEY=sk-... python examples/basic_usage.py
```

Inline env vars override `.env` values, so you can keep `.env` set to
mock mode and only override for ad-hoc runs.

## basic_usage.py

Three `ingest()` calls followed by native `Graph.search()` and `Graph.associate()`
lookups on the unified `Graph` kernel (full multi-turn queries are agent-driven via
`mcs_agent`; the retired `query_engine.locate_seeds()` and `mcs.query()` APIs are no
longer available).

## wiki_example.py

Three document chunks ingested with `doc_id` / `chunk_id` metadata, then two
independent `Graph.search()` lookups. Multi-turn conversation continuity is handled
by `mcs_agent`'s bounded working set — the underlying read primitives stay stateless.

## Mode / variable summary

| Variable | Default | Effect |
|----------|---------|--------|
| `MCS_LLM_MODE` | `mock` | `mock` = scripted MockLLM, no network. `real` = DeepSeekLLMPlugin. |
| `DEEPSEEK_API_KEY` | _(unset)_ | Required when `MCS_LLM_MODE=real`. |
| `DEEPSEEK_MODEL` | `deepseek-chat` | DeepSeek model id used in real mode. |

## What you should see

In **mock mode** the demos verify that the framework wiring (plugin
chains, pipeline orchestration, `WriteContext` flow, `QueryContext`
flow) is intact. The "intelligence" is scripted, so don't read too much
into the specific names returned.

In **real mode** the LLM does the actual concept extraction / relation
judgment / direction selection. Output quality depends on the prompts
in `mcs/prompts/` and the model behind `DeepSeekLLMPlugin`.
