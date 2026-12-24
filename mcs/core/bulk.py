"""Parallel extraction with ordered commits through Graph.ingest."""

import hashlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from pathlib import Path

from mcs.stores.graph_store import REALITY

from .checkpoint import read, write
from .ingest import EXTRACT, validate
from .request_budget import BudgetError, request_scope


def isolate_invalid(text, data):
    """Quarantine unsupported claims and their dependents, never relax source validation."""
    accepted = {"entities": [], "facts": [], "events": []}
    rejected = []
    for section in accepted:
        items = data.get(section)
        if not isinstance(items, list):
            raise ValueError("Incomplete extraction")
        for item in items:
            accepted[section].append(item)
            try:
                validate(text, accepted)
                if section == "entities" and (
                    not all(isinstance(a, str) for a in item.get("aliases", []))
                    or not isinstance(item.get("description") or "", str)
                ):
                    raise ValueError("Invalid identity")
                if not isinstance(item.get("anchor") or "", str):
                    raise ValueError("Invalid anchor")
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
                accepted[section].pop()
                rejected.append(dict(section=section, item=item, error=str(exc)[:120]))
    if rejected:
        accepted["rejected"] = rejected
    return accepted


def extract(writer, text, path):
    fp = _extract_fingerprint(writer)
    meta_path = path.with_suffix(".meta.json")
    if path.exists():
        if not meta_path.exists() or read(meta_path) != fp:
            raise ValueError(
                f"Extraction cache mismatch for {path.name}: model or prompt changed. "
                "Clear the checkpoint directory or resume with the original model and prompt."
            )
        result = read(path)
        validate(text, result)
        return result
    prompt = text
    best = None
    for attempt in range(4):
        try:
            with request_scope(writer.budget):
                data = writer.ask(EXTRACT, prompt)
            result = isolate_invalid(text, data)
            if result.get("rejected"):
                if best is None or len(result["rejected"]) < len(best["rejected"]):
                    best = result
                if attempt < 1 or not best["entities"] and attempt < 3:
                    raise ValueError("Invalid evidence")
                result = best
            validate(text, result)
            write(meta_path, fp)
            write(path, result)
            return result
        except BudgetError:
            raise
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            if attempt == 3:
                if best is None:
                    # Preserve the source for retrieval, without asserting any claims.
                    best = dict(
                        entities=[],
                        facts=[],
                        events=[],
                        rejected=[
                            dict(section="unparsed_chunk", error=type(exc).__name__, attempts=4)
                        ],
                    )
                write(meta_path, fp)
                write(path, best)
                return best
            from .ingest import EXTRACT_RETRY

            prompt = f"{EXTRACT_RETRY}Error type: {type(exc).__name__}.\nEnsure all refs are declared.\n{text}"


def _extract_fingerprint(writer):
    llm = getattr(writer, "llm", None)
    model = str(getattr(llm, "model", None) or type(llm).__name__)
    return {
        "model": model,
        "prompt_sha": hashlib.sha256(EXTRACT.encode("utf-8")).hexdigest(),
    }


def batches(jobs, width):
    """At most one chunk per article per wave, preserving order inside the article."""
    docs = {}
    for job in jobs:
        docs.setdefault(job[1], deque()).append(job)
    active = deque(docs.values())
    while active:
        queues = [active.popleft() for _ in range(min(width, len(active)))]
        yield [q.popleft() for q in queues]
        active.extendleft(q for q in reversed(queues) if q)


def speculate(writer, future):
    data = deepcopy(future.result())
    memo = {}
    with request_scope(writer.budget), writer.reuse_decisions(memo):
        writer.resolve(data, REALITY)
    return data, memo


def prepared(g, jobs, folder, workers, width):
    waves = iter(batches(jobs, width))
    with ThreadPoolExecutor(workers) as reads, ThreadPoolExecutor(width) as choices:
        waiting = deque()
        pending = {}
        while True:
            pending = {path: f for path, f in pending.items() if not f.done()}
            while len(waiting) * width < max(workers * 4, width * 3):
                wave = next(waves, None)
                if not wave:
                    break
                items = []
                for job in wave:
                    part = job[0]
                    path = folder / "cache" / (hashlib.sha256(part.encode()).hexdigest() + ".json")
                    # Identical parts share one extraction and cache writer.
                    # Each document still resolves and commits its own copy.
                    if path not in pending:
                        pending[path] = reads.submit(copy_context().run, extract, g.writer, part, path)
                    items.append((job, pending[path]))
                waiting.append(items)
            if not waiting:
                return
            items = waiting.popleft()
            if len(items) == 1:
                job, future = items[0]
                yield job, deepcopy(future.result()), {}
                continue
            # No graph writes until the whole read-only wave has finished.
            futures = [choices.submit(copy_context().run, speculate, g.writer, f) for _, f in items]
            ready = [f.result() for f in futures]
            for (job, _), (data, memo) in zip(items, ready, strict=True):
                yield job, data, memo


def ingest_documents(g, documents, checkpoint, chunk_chars, workers, width, progress):
    if not 1 <= workers <= 64 or not 1 <= width <= 64:
        raise ValueError("Expected 1 to 64 workers")
    folder = Path(checkpoint)
    (folder / "cache").mkdir(parents=True, exist_ok=True)
    jobs = []
    seen = set()
    for name, text in documents:
        if not name or name in seen:
            raise ValueError("Expected unique document IDs")
        seen.add(name)
        with g.lock:
            parts, original, doc = g._document_parts(text, name, REALITY, chunk_chars, None)
        done = {
            k
            for (k,) in g.store.rows(
                "SELECT chunk FROM documents WHERE universe=? AND doc=?", REALITY, doc
            )
        }
        pos = 0
        for i, part in enumerate(parts):
            if str(i) not in done:
                jobs.append((part, doc, str(i), original, pos))
            pos += len(part)

    state = dict(remaining=len(jobs), stored=0, rejected=0)
    if progress:
        progress(state.copy())
    if width > 1 and g.index.encoder:
        missing = g.store.rows(
            """SELECT j.obj FROM vector_jobs j JOIN nodes n ON n.id=j.obj
            LEFT JOIN vectors v ON v.obj=j.obj AND v.model=? WHERE v.obj IS NULL""",
            g.index.encoder.fingerprint,
        )
        g.index.prepare_centers([k for (k,) in missing])
    for (part, doc, chunk, original, pos), data, memo in prepared(g, jobs, folder, workers, width):
        if data.get("rejected"):
            folder.joinpath("quarantine").mkdir(exist_ok=True)
            write(
                folder / "quarantine" / f"{original}-{chunk}.json",
                dict(doc=doc, chunk=chunk, rejected=data["rejected"]),
            )
        with g.writer.reuse_decisions(memo):
            g.ingest(
                part,
                doc=doc,
                chunk=chunk,
                location=(original, pos),
                data=data,
                defer_neighborhoods=width > 1,
            )

        state.update(
            remaining=state["remaining"] - 1,
            stored=state["stored"] + 1,
            last_doc=doc,
            last_chunk=chunk,
            rejected=state["rejected"] + len(data.get("rejected", [])),
        )
        if progress:
            progress(state.copy())
    if progress:
        progress(dict(state, status="indexing"))
    if width > 1 and g.index.encoder:
        g.index.refresh(10000, batch_size=256)
    else:
        g.index.refresh(10000)
    state["index_ready"] = (
        not g.store.rows("SELECT 1 FROM vector_jobs LIMIT 1")
        and not g.index.has_incompatible_vectors()
    )
    return state
