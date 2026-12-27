"""Export natural Agent queries for official MultiHop-RAG text matching."""

import argparse
import copy
import hashlib
import os
import random
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path

from bench.stress.admission import backup
from mcs import Embedding, RequestBudget
from mcs.core.checkpoint import read, write
from mcs.core.provenance import verified_span
from mcs.core.ranking import rerank_complementary
from mcs_agent import create_agent

from .data import MultiHopDataLoader
from .full_eval import CachedMeter, CappedModel


@contextmanager
def run_lock(folder):
    """OS releases the lock when a worker exits or loses power."""
    with (folder / "run.lock").open("a+b") as lock:
        lock.seek(0)
        if lock.read(1) == b"":
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def question_set(queries, baseline_ids, *, count, seed, all_questions):
    rng = random.Random(seed)
    if all_questions:
        return rng.sample(queries, len(queries))
    excluded = set(baseline_ids)
    return rng.sample(
        [q for q in queries if q.question_type != "null_query" and q.query_id not in excluded],
        count,
    )


def cached_answers(folder, questions):
    """Only validated per-question atomic files count as completed."""
    rows = {}
    for q in questions:
        path = folder / f"{q.query_id}.json"
        if path.exists():
            row = read(path)
            if (
                row["id"] != q.query_id
                or row["query"] != q.query
                or row["question_type"] != q.question_type
                or row["gold_list"] != [dict(fact=e.fact, url=e.url) for e in q.evidence_list]
                or not all(
                    k in row for k in ("retrieval_list", "full_chunks", "graph_source_blocks")
                )
            ):
                raise ValueError(f"Invalid saved answer: {q.query_id}")
            rows[q.query_id] = row
    return rows


def code_fingerprint():
    root = Path(__file__).resolve().parents[2]
    paths = [
        *sorted((root / "mcs").rglob("*.py")),
        *sorted((root / "mcs_agent").rglob("*.py")),
        *sorted((root / "bench").glob("multihop_rag/*.py")),
        root / "bench/stress/admission.py",
    ]
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _rerank_entries(query: str | None, items: list[dict]) -> list[dict]:
    if not query or len(items) <= 1:
        return items
    indices = [str(i) for i in range(len(items))]
    head = rerank_complementary(
        query, indices, lambda k: items[int(k)]["text"], top_k=min(10, len(items))
    )
    head_set = set(head)
    tail = [k for k in indices if k not in head_set]
    return [items[int(k)] for k in (*head, *tail)]


def retrieval_lists(graph, trace, *, query: str | None = None):
    """Rank unique read spans and covered chunks; reranks complementarily when ``query`` is given."""
    excerpts: list[dict] = []
    full_chunks: dict[str, dict] = {}
    for ref, observation in trace.observations.items():
        if observation["tool"] != "read_source":
            continue
        for span in observation["spans"]:
            entry = verified_span(graph.store, span)
            if entry is None:
                raise ValueError(f"Unverifiable source span: {ref}")
            source, url, body, coords, _, pos, excerpt = entry
            end = pos + len(excerpt)
            # Upgrade an earlier contained span in place; append disjoint/later pages (e.g. start=4000+).
            merged = False
            for idx, prev in enumerate(excerpts):
                if prev["source"] != source or prev["coords"] != coords:
                    continue
                if prev["start"] <= pos and end <= prev["end"]:
                    merged = True
                    break
                if pos <= prev["start"] and prev["end"] <= end:
                    excerpts[idx] = dict(
                        text=excerpt, source=source, url=url, coords=coords, start=pos, end=end
                    )
                    merged = True
                    break
            if not merged:
                excerpts.append(
                    dict(text=excerpt, source=source, url=url, coords=coords, start=pos, end=end)
                )
            if coords == "document":
                orig_rows = graph.store.rows(
                    "SELECT original FROM source_locations WHERE source=?", source
                )
                if orig_rows and orig_rows[0][0]:
                    siblings = graph.store.rows(
                        "SELECT d.id, d.doc, d.body, l.pos FROM source_locations l "
                        "JOIN documents d ON d.id=l.source WHERE l.original=? ORDER BY l.pos, d.id",
                        orig_rows[0][0],
                    )
                    for sib_id, sib_url, sib_body, sib_pos in siblings:
                        if sib_pos is not None and sib_pos < end and sib_pos + len(sib_body) > pos:
                            full_chunks.setdefault(
                                sib_id, dict(text=sib_body, source=sib_id, url=sib_url)
                            )
                    continue
            full_chunks.setdefault(source, dict(text=body, source=source, url=url))
    ex_items = [dict(text=e["text"], source=e["source"], url=e["url"]) for e in excerpts]
    ch_items = list(full_chunks.values())
    return _rerank_entries(query, ex_items), _rerank_entries(query, ch_items)


def graph_source_blocks(graph, trace, question):
    """Project observed graph records to their complementarily ranked source chunks."""
    observed = dict.fromkeys(key for record in trace.observations.values() for key in record["ids"])
    hints = graph.source_candidates(observed, question, question, limit=10)
    blocks = []
    for hint in hints:
        source = hint["source"]
        body, url = graph.store.rows("SELECT body,doc FROM documents WHERE id=?", source)[0]
        blocks.append(dict(text=body, source=source, url=url))
    return _rerank_entries(question, blocks)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--seed", type=int, default=20261221)
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--cap", type=int, default=2000000)
    parser.add_argument(
        "--all", action="store_true", help="Run every query, including null queries"
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--prompt-profile", type=Path, help="Explicit evaluation prompt configuration"
    )
    parser.add_argument("--source-graph", type=Path, help="Use this verified graph snapshot")
    parser.add_argument(
        "--metacognition-mode",
        choices=("off", "state", "hint", "policy"),
        default=None,
    )
    args = parser.parse_args()
    args.window = 50000
    if not 1 <= args.workers <= 64 or args.count < 1 or args.cap < args.window:
        parser.error("Invalid worker count, sample size or cap")
    args.folder.mkdir(parents=True, exist_ok=args.resume)
    with run_lock(args.folder):
        evaluate(args)


def evaluate(args):
    baseline = read(args.baseline / "config.json")
    docs, queries = MultiHopDataLoader().load()
    if hashlib.sha256(repr(docs).encode()).hexdigest() != baseline["corpus"]:
        raise ValueError("Source corpus differs from the baseline")
    selected = question_set(
        queries, baseline["ids"], count=args.count, seed=args.seed, all_questions=args.all
    )
    if len({q.query_id for q in selected}) != len(selected):
        raise ValueError("Duplicate query IDs")
    profile = read(args.prompt_profile) if args.prompt_profile else None
    if profile is not None and (
        set(profile) != {"system_prompt", "policy", "tool_descriptions"}
        or not isinstance(profile["system_prompt"], str)
        or not isinstance(profile["policy"], str)
        or not isinstance(profile["tool_descriptions"], dict)
        or not all(isinstance(v, str) for v in profile["tool_descriptions"].values())
    ):
        raise ValueError("Invalid prompt profile")
    source_graph = (args.source_graph or args.baseline / "graph.db").resolve()
    config = dict(
        ids=[q.query_id for q in selected],
        questions=hashlib.sha256(repr(selected).encode()).hexdigest(),
        seed=args.seed,
        model=args.model,
        base_url=args.base_url,
        baseline=str(args.baseline.resolve()),
        baseline_corpus=baseline["corpus"],
        code=code_fingerprint(),
        window=args.window,
        all_questions=args.all,
        policy="default",
    )
    if profile is not None:
        config["policy"] = "explicit-profile"
        config["prompt_profile"] = profile
    if args.source_graph is not None:
        config["source_graph"] = str(source_graph)
    if args.metacognition_mode is not None:
        config["metacognition_mode"] = args.metacognition_mode
    config["evidence_rerank"] = "complementary-v1"
    config_path = args.folder / "config.json"
    if config_path.exists():
        if read(config_path) != config:
            raise ValueError("Resume configuration or code changed")
    else:
        write(config_path, config)
    path = args.folder / "graph.db"
    if not path.exists():
        if any((args.folder / f"{q.query_id}.json").exists() for q in selected):
            raise ValueError("Missing original graph snapshot")
        staging = args.folder / "graph.partial.db"
        backup(source_graph, staging)
        staging.replace(path)
    rows = cached_answers(args.folder, selected)
    model = CappedModel(args)
    meter = CachedMeter(Embedding(timeout=60))
    if meter.encode(["health"]).shape != (1, 1024):
        raise ValueError("Expected original embedding service")
    agent = create_agent(
        str(path), llm=model, embedding=meter, budget=RequestBudget(strict=False),
        allow_learn=False, citation_memory=False,
        metacognition_mode=args.metacognition_mode,
    )
    if profile is not None:
        from mcs_agent import focus

        focus.POLICY = profile["policy"]
        agent.system_prompt = profile["system_prompt"]
        agent.schemas = copy.deepcopy(agent.schemas)
        for schema in agent.schemas:
            function = schema["function"]
            if function["name"] in profile["tool_descriptions"]:
                function["description"] = profile["tool_descriptions"][function["name"]]
    graph = agent.memory

    def run(q):
        local = copy.copy(agent)
        traces = []
        local.on_trace = traces.append
        answer = local.chat(q.query)
        if model.blocked or not traces:
            raise RuntimeError("Missing real query trace or budget exhausted")
        trace = traces[-1]
        if not trace.llm_calls:
            raise RuntimeError("No successful model call")
        excerpts, chunks = retrieval_lists(graph, trace, query=q.query)
        candidates = graph_source_blocks(graph, trace, q.query)
        record = dict(
            id=q.query_id,
            query=q.query,
            question_type=q.question_type,
            answer=answer,
            termination=trace.termination,
            seconds=trace.total_latency_ms / 1000,
            gold_list=[dict(fact=e.fact, url=e.url) for e in q.evidence_list],
            retrieval_list=excerpts,
            full_chunks=chunks,
            graph_source_blocks=candidates,
            observations=trace.observations,
            ranked_docs=trace.ranked_docs,
            ranked_used=trace.ranked_used,
            evidence=trace.evidence,
            source_flow=trace.source_flow,
            tools=[t.tool_name for t in trace.tool_calls],
            tokens=trace.total_tokens,
            event_counts=dict(Counter(e.kind for e in trace.context_events)),
        )
        write(args.folder / f"{q.query_id}.json", record)
        return record

    def progress(status, error=None):
        from collections import Counter

        write(
            args.folder / "progress.json",
            dict(
                status=status,
                completed=len(rows),
                total=len(selected),
                workers=args.workers,
                terminations=Counter(r["termination"] for r in rows.values()),
                vector_errors=meter.errors,
                error=error,
                updated=time.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )

    try:
        if graph.store.rows("SELECT 1 FROM vector_jobs LIMIT 1"):
            raise RuntimeError("Incomplete vector index")
        if {r[0] for r in graph.store.rows("SELECT DISTINCT model FROM vectors")} != {
            meter.fingerprint
        }:
            raise RuntimeError("Embedding model differs from baseline")
        progress("running")
        pending = [q for q in selected if q.query_id not in rows]
        with ThreadPoolExecutor(args.workers) as pool:
            futures = {pool.submit(run, q): q for q in pending}
            try:
                for future in as_completed(futures):
                    row = future.result()
                    rows[row["id"]] = row
                    progress("running")
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
        rows = cached_answers(args.folder, selected)
        for file, field in (
            ("official-excerpts.json", "retrieval_list"),
            ("official-chunks.json", "full_chunks"),
            ("official-graph-sources.json", "graph_source_blocks"),
        ):
            write(
                args.folder / file,
                [
                    dict(
                        id=row["id"],
                        query=row["query"],
                        question_type=row["question_type"],
                        gold_list=row["gold_list"],
                        retrieval_list=row[field],
                    )
                    for q in selected
                    for row in [rows[q.query_id]]
                ],
            )
        write(args.folder / "summary.json", dict(completed=len(rows), vector_errors=meter.errors))
        progress("complete")
    except BaseException as exc:
        rows = cached_answers(args.folder, selected)
        progress("paused", type(exc).__name__)
        raise
    finally:
        graph.shutdown()


if __name__ == "__main__":
    main()
