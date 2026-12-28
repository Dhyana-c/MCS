"""Official LoCoMo corpus through the native MCS graph and default agent.

Raw results stay in ignored outputs. Resume requires unchanged data, code/settings.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import random
import re
import shutil
import string
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean

from bench.locomo.answer_format import FORMAT_ONLY_PROMPT, LoCoMoAnswerFormatter
from bench.locomo.builder import format_session_text
from bench.locomo.data import DATA_DIR, LoCoMoSession, LoCoMoTurn, parse_timestamp
from bench.multihop_rag.full_eval import CachedMeter, CappedModel
from bench.multihop_rag.official_probe import code_fingerprint, run_lock
from bench.stress.admission import backup
from mcs import Embedding, RequestBudget
from mcs.core import provenance
from mcs.core.checkpoint import read, write
from mcs.core.ingest import RESOLVE, validate
from mcs.stores.graph_store import REALITY
from mcs_agent import create_agent

DEFAULT_DATA = DATA_DIR / "locomo_repo" / "data" / "locomo10.json"


def participant_resolve_prompt(record):
    conv = record["conversation"]
    participants = json.dumps(
        {"P1": conv["speaker_a"], "P2": conv["speaker_b"]}, ensure_ascii=False
    )
    return (
        "\n本次实体消歧的数据来自同一段具有明确说话者身份的对话。"
        f"对话内已知参与者映射为 {participants}。"
        "以下规则优先于关于同名不确定的默认规则："
        "所有指向同一位已知对话参与者的实体必须合并为同一人。"
        "如果待比较实体与候选实体具有相同的参与者姓名或身份编号，并且没有原文证据表明是另一个同名人，"
        "必须选择其中一个已有候选，禁止仅因经历、爱好、职业、身份描述、家庭状态或引用片段不同而拆分。"
        "说话者之外的同名第三人、其他实体仍须正常语义消歧；两个不同的参与者不得合并。"
        "只执行实体身份判定，输出仍严格遵循 matches 格式。"
    )


def entity_resolution_messages(messages, addendum):
    """Only amend the final payload of entity disambiguation, preserving fact resolution."""
    if not addendum or not messages or messages[0]["content"] != RESOLVE:
        return messages
    groups = json.loads(messages[1]["content"])
    if not groups or not all(isinstance(g.get("item"), dict) for g in groups):
        return messages
    return [{**messages[0], "content": RESOLVE + addendum}, *messages[1:]]


class SpeakerIdentityModel(CappedModel):
    """Use the same capped meter; change only the entity-resolution provider payload."""

    def __init__(self, args, addendum):
        super().__init__(args)
        self.addendum = addendum

    def prepare_payload(self, messages, tools):
        return super().prepare_payload(entity_resolution_messages(messages, self.addendum), tools)


def reuse_extraction_cache(source, target, layouts, config):
    """Verify and copy every cached extraction by its immutable source body hash."""
    previous = read(source / "config.json")
    for key in (
        "data_sha",
        "sample",
        "model",
        "base_url",
        "chunk",
        "caption",
        "code",
        "speaker_identity",
    ):
        if previous.get(key) != config[key]:
            raise ValueError(f"Incompatible extraction cache: {key}")
    build = read(source / "build.json")
    if build["result"]["remaining"] or not build["result"]["index_ready"]:
        raise ValueError("Source build is incomplete")
    target.mkdir(parents=True, exist_ok=True)
    for parts in layouts.values():
        for body in parts:
            name = hashlib.sha256(body.encode()).hexdigest() + ".json"
            src = source / "build" / "cache" / name
            dst = target / name
            validate(body, read(src))
            if dst.exists():
                if dst.read_bytes() != src.read_bytes():
                    raise ValueError(f"Cached extraction has changed: {name}")
            else:
                shutil.copyfile(src, dst)


def speaker_parts(timestamp, turns, identities, roster, chunk_chars):
    """Keep complete utterances and the authoritative participant roster in every chunk."""
    header = roster + "\n"
    parts = []
    current = header
    for turn in turns:
        identity = identities[turn.speaker]
        line = f"[{timestamp}] Speaker {identity} ({turn.speaker}): {turn.text}"
        if turn.caption:
            line += f" [shared image: {turn.caption}]"
        line += "\n"
        if len(header) + len(line) > chunk_chars:
            raise ValueError("A complete dialogue turn exceeds the configured chunk size")
        if current != header and len(current) + len(line) > chunk_chars:
            parts.append(current)
            current = header
        current += line
    if current != header:
        parts.append(current)
    return parts


def sessions(record, *, speaker_identity=False, chunk_chars=1400, layouts=None):
    """Preserve speaker, exact utterances, supplied captions and session time."""
    conversation = record["conversation"]
    if speaker_identity:
        identities = {
            conversation["speaker_a"]: "P1",
            conversation["speaker_b"]: "P2",
        }
        if len(identities) != 2:
            raise ValueError("Expected two distinguishable conversation participants")
        roster = ", ".join(f"{identity}={name}" for name, identity in identities.items())
        roster = f"Conversation {record['sample_id']}, participants {roster}."
    for key in sorted(
        (k for k in conversation if re.fullmatch(r"session_\d+", k)),
        key=lambda k: int(k.split("_")[1]),
    ):
        number = int(key.split("_")[1])
        timestamp = conversation[key + "_date_time"]
        turns = [
            LoCoMoTurn(t["speaker"], t["text"], t["dia_id"], number, t.get("blip_caption"))
            for t in conversation[key]
        ]
        session = LoCoMoSession(number, timestamp, parse_timestamp(timestamp).isoformat(), turns)
        if speaker_identity:
            parts = speaker_parts(timestamp, turns, identities, roster, chunk_chars)
            if layouts is not None:
                layouts[key] = parts
            yield key, "".join(parts), turns
        else:
            yield key, format_session_text(session), turns


def select_questions(record, count, seed, *, exclude_adversarial=False, only_adversarial=False):
    if exclude_adversarial and only_adversarial:
        raise ValueError("Conflicting adversarial filters")
    if count is not None and count < 1:
        raise ValueError("Question count must be positive")
    rows = [
        (i, q) for i, q in enumerate(record["qa"])
        if (not exclude_adversarial or q["category"] != 5)
        and (not only_adversarial or q["category"] == 5)
    ]
    if count is None or count >= len(rows):
        return rows
    rng = random.Random(seed)
    groups = {}
    for i, q in rows:
        groups.setdefault(q["category"], []).append((i, q))
    for group in groups.values():
        rng.shuffle(group)
    selected = []
    while len(selected) < count:
        for category in sorted(groups):
            if groups[category] and len(selected) < count:
                selected.append(groups[category].pop())
    return sorted(selected)


def official_score(reply, q):
    """LoCoMo official task_eval/evaluation.py F1/adversarial rules, with raw reply."""
    from nltk.stem import PorterStemmer

    stem = PorterStemmer().stem

    def tokens(value):
        value = str(value).lower().translate(str.maketrans("", "", string.punctuation))
        value = re.sub(r"\b(a|an|the|and)\b", " ", value)
        return [stem(word) for word in value.split()]

    def f1(pred, gold):
        a, b = tokens(pred), tokens(gold)
        shared = sum((Counter(a) & Counter(b)).values())
        return 2 * shared / (len(a) + len(b)) if shared else 0.0

    category = q["category"]
    if category == 5:
        return float(any(s in reply.lower() for s in ("no information available", "not mentioned")))
    gold = str(q.get("answer", ""))
    if category == 3:
        gold = gold.split(";")[0].strip()
    if category == 1:
        return mean(
            max(f1(p.strip(), g.strip()) for p in reply.split(",")) for g in gold.split(",")
        )
    return f1(reply, gold)


def read_turn_ids(graph, trace, turn_ranges):
    """Only verified source reads count. Match full or overlapping utterances by coordinates."""
    seen, full = set(), set()
    for observation in trace.observations.values():
        if observation["tool"] != "read_source":
            continue
        for span in observation["spans"]:
            entry = provenance.verified_span(graph.store, span)
            if not entry:
                raise ValueError("Unverifiable source span")
            source, url, _, coords, _, pos, excerpt = entry
            if coords == "chunk":
                rows = graph.store.rows("SELECT pos FROM source_locations WHERE source=?", source)
                if not rows:
                    continue
                pos += rows[0][0]
            end = pos + len(excerpt)
            for key, a, b in turn_ranges.get(url, ()):
                if pos < b and end > a:
                    seen.add(key)
                if pos <= a and end >= b:
                    full.add(key)
    return sorted(seen), sorted(full)


def ranges_for_turns(docs):
    result = {}
    for doc, body, turns in docs:
        pos = 0
        entries = []
        for turn in turns:
            start = body.index(turn.text, pos)
            end = start + len(turn.text)
            entries.append((turn.dia_id, start, end))
            pos = body.index("\n", end) + 1 if "\n" in body[end:] else len(body)
        result[doc] = entries
    return result


def split_evidence_ids(values):
    """Normalize malformed LoCoMo evidence entries (';', whitespace, 'D:11:26', 'D')."""
    out = []
    for raw in values:
        for tok in re.split(r"[;,\s]+", str(raw).strip()):
            if not tok:
                continue
            fixed = re.sub(r"^D:(\d+):(\d+)$", r"D\1:\2", tok)
            if re.fullmatch(r"D\d+:\d+", fixed):
                out.append(fixed)
    return out


def summarize(rows):
    def stats(items):
        if not items:
            return {}
        scored = [r for r in items if r["category"] != 5 and split_evidence_ids(r["gold_turns"])]
        return dict(
            n=len(items),
            official_score=mean(r["score"] for r in items),
            average_tokens=mean(r["tokens"] for r in items),
            average_seconds=mean(r["seconds"] for r in items),
            evidence_n=len(scored),
            evidence_recall=mean(
                len(set(split_evidence_ids(r["gold_turns"])) & set(r["read_turns"]))
                / len(set(split_evidence_ids(r["gold_turns"])))
                for r in scored
            )
            if scored
            else None,
            all_evidence_read=mean(
                set(split_evidence_ids(r["gold_turns"])) <= set(r["read_turns"]) for r in scored
            )
            if scored
            else None,
        )

    return {
        "overall": stats(rows),
        "categories": {str(c): stats([r for r in rows if r["category"] == c]) for c in range(1, 6)},
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--data", type=Path, default=DEFAULT_DATA)
    p.add_argument("--sample", default="conv-26")
    p.add_argument("--count", type=int)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--build-workers", type=int, default=8)
    p.add_argument("--chunk", type=int, default=1400)
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--cap", type=int, default=12_000_000)
    p.add_argument("--resume", action="store_true")
    p.add_argument(
        "--speaker-identity",
        action="store_true",
        help="Preserve stable conversation-local participant IDs from the raw speaker fields",
    )
    p.add_argument(
        "--strict-participant-resolution",
        action="store_true",
        help="Experimental conversation-local participant identity rule for entity resolution",
    )
    p.add_argument(
        "--extraction-cache",
        type=Path,
        help="Reuse verified extraction cache without copying the graph",
    )
    p.add_argument("--answer-format", choices=("default", "postprocess"), default="default")
    p.add_argument(
        "--source-run", type=Path, help="Copy an already complete graph for the same conversation"
    )
    p.add_argument(
        "--format-source", type=Path, help="Format cached answers only; requires postprocess mode"
    )
    args = p.parse_args()
    if args.count is not None and args.count < 1:
        p.error("--count must be positive")
    if args.strict_participant_resolution and not args.speaker_identity:
        p.error("--strict-participant-resolution requires --speaker-identity")
    if args.extraction_cache and (
        not args.speaker_identity or args.source_run or args.format_source
    ):
        p.error("--extraction-cache requires --speaker-identity and a new graph")
    if args.format_source and args.answer_format != "postprocess":
        p.error("--format-source requires --answer-format postprocess")
    if args.format_source and not args.source_run:
        args.source_run = args.format_source
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        evaluate(args)


def evaluate(args):
    if not os.environ.get("MCS_API_KEY"):
        import getpass

        os.environ["MCS_API_KEY"] = getpass.getpass("MCS API key: ")
    raw = args.data.read_bytes()
    dataset = json.loads(raw)
    record = next(r for r in dataset if r["sample_id"] == args.sample)
    layouts = {}
    docs = list(
        sessions(
            record, speaker_identity=args.speaker_identity, chunk_chars=args.chunk, layouts=layouts
        )
    )
    selected = select_questions(record, args.count, args.seed)
    resolve_addendum = (
        participant_resolve_prompt(record) if args.strict_participant_resolution else None
    )
    args.folder.mkdir(parents=True, exist_ok=True)
    config = dict(
        data_sha=hashlib.sha256(raw).hexdigest(),
        sample=args.sample,
        ids=[i for i, _ in selected],
        model=args.model,
        base_url=args.base_url,
        window=args.window,
        chunk=args.chunk,
        code=code_fingerprint(),
        runner=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        caption="original blip_caption",
        speaker_identity=args.speaker_identity,
        entity_resolve_addendum=resolve_addendum,
        extraction_cache=str(args.extraction_cache.resolve()) if args.extraction_cache else None,
        query="default native agent",
        answer_format=args.answer_format,
        answer_prompt=FORMAT_ONLY_PROMPT if args.answer_format == "postprocess" else None,
        formatter_code=hashlib.sha256(
            Path(__file__).with_name("answer_format.py").read_bytes()
        ).hexdigest(),
        format_source=str(args.format_source.resolve()) if args.format_source else None,
        source_run=str(args.source_run.resolve()) if args.source_run else None,
    )
    cp = args.folder / "config.json"
    if cp.exists():
        if not args.resume or read(cp) != config:
            raise ValueError("Resume needs identical configuration/code/data")
    else:
        write(cp, config)
    if args.source_run:
        source = args.source_run.resolve()
        if source == args.folder.resolve():
            raise ValueError("Source run must be different from the output directory")
        source_config = read(source / "config.json")
        if source_config.get("speaker_identity", False) != config["speaker_identity"]:
            raise ValueError("Incompatible source run: speaker identity preprocessing")
        if source_config.get("entity_resolve_addendum") != config["entity_resolve_addendum"]:
            raise ValueError("Incompatible source run: entity resolution policy")
        for key in ("data_sha", "sample", "model", "base_url", "chunk", "caption", "code"):
            if source_config[key] != config[key]:
                raise ValueError(f"Incompatible source run: {key}")
        build = read(source / "build.json")
        if build["result"]["remaining"] or not build["result"]["index_ready"]:
            raise ValueError("Source graph is incomplete")
        graph_path = args.folder / "graph.db"
        if not graph_path.exists():
            if any(args.folder.glob("q-*.json")):
                raise ValueError("Missing original graph snapshot")
            staging = args.folder / "graph.partial.db"
            backup(source / "graph.db", staging)
            staging.replace(graph_path)
        if not (args.folder / "build.json").exists():
            write(args.folder / "build.json", build)
    if args.extraction_cache:
        reuse_extraction_cache(
            args.extraction_cache.resolve(), args.folder / "build" / "cache", layouts, config
        )
    model = SpeakerIdentityModel(args, resolve_addendum)
    meter = CachedMeter(Embedding(timeout=60))
    if meter.encode(["health"]).shape != (1, 1024):
        raise ValueError("Expected BGE-M3 embedding service")
    agent = create_agent(
        str(args.folder / "graph.db"),
        citation_memory=False,
        llm=model,
        embedding=meter,
        budget=RequestBudget(window=args.window, strict=False, output=8192),
        allow_learn=False,
    )
    formatter = (
        LoCoMoAnswerFormatter(model, RequestBudget(window=args.window, strict=False, output=1024))
        if args.answer_format == "postprocess"
        else None
    )
    graph = agent.memory
    progress_file = args.folder / "progress.json"

    def progress(state):
        write(progress_file, state)
        print(state, flush=True)

    try:
        if not (args.folder / "build.json").exists():
            # Register the preprocessor's deterministic layout using the existing
            # provenance API. The native bulk writer reuses these immutable parts.
            for name, body, _ in docs:
                if name in layouts:
                    provenance.manifest(graph.store, body, name, REALITY, None, layouts[name])
            result = graph.ingest_documents(
                [(name, text) for name, text, _ in docs],
                checkpoint=args.folder / "build",
                chunk_chars=args.chunk,
                workers=args.build_workers,
                resolve_workers=4,
                progress=lambda state: progress({"phase": "build", **state}),
            )
            for name, text, _ in docs:
                actual = "".join(
                    r[0]
                    for r in graph.store.rows(
                        "SELECT body FROM documents WHERE doc=? ORDER BY cast(chunk AS INTEGER)",
                        name,
                    )
                )
                if actual != text:
                    raise ValueError(f"Incomplete source {name}")
            write(
                args.folder / "build.json",
                dict(
                    result=result,
                    usage=dict(model.counts),
                    graph=graph.graph_summary(),
                    vector_errors=meter.errors,
                ),
            )
        turns = ranges_for_turns(docs)
        rows = {}
        for i, q in selected:
            f = args.folder / f"q-{i}.json"
            if f.exists():
                r = read(f)
                if r["question"] != q["question"]:
                    raise ValueError("Cached question mismatch")
                rows[i] = r

        def query_one(i, q):
            if args.format_source:
                original = read(args.format_source / f"q-{i}.json")
                if original["question"] != q["question"] or original["category"] != q["category"]:
                    raise ValueError("Cached format source question mismatch")
                if "raw_reply" in original:
                    raise ValueError("Format source must contain unformatted answers")
                start = time.monotonic()
                reply, tokens = formatter(q["question"], original["reply"])
                row = dict(
                    original,
                    raw_reply=original["reply"],
                    reply=reply,
                    score=official_score(reply, q),
                    format_tokens=tokens,
                    tokens=original["tokens"] + tokens,
                    seconds=original["seconds"] + time.monotonic() - start,
                )
                write(args.folder / f"q-{i}.json", row)
                return i, row
            local = copy.copy(agent)
            traces = []
            local.on_trace = traces.append
            start = time.monotonic()
            reply = local.chat(q["question"])
            if (
                model.blocked
                or not traces
                or not traces[-1].llm_calls
                or traces[-1].total_tokens is None
            ):
                raise RuntimeError("Missing complete model usage or budget exhausted")
            trace = traces[-1]
            if trace.termination == "error":
                raise RuntimeError("Query error")
            actual, full = read_turn_ids(graph, trace, turns)
            row = dict(
                id=i,
                question=q["question"],
                category=q["category"],
                reply=reply,
                score=official_score(reply, q),
                gold_turns=q.get("evidence", []),
                read_turns=actual,
                full_turns=full,
                tokens=trace.total_tokens,
                seconds=time.monotonic() - start,
                termination=trace.termination,
                observations=trace.observations,
                used_refs=trace.used_refs,
                tools=[t.tool_name for t in trace.tool_calls],
            )
            if formatter is not None:
                formatted, tokens = formatter(q["question"], reply)
                row.update(
                    raw_reply=reply,
                    reply=formatted,
                    score=official_score(formatted, q),
                    format_tokens=tokens,
                    tokens=trace.total_tokens + tokens,
                    seconds=time.monotonic() - start,
                )
            write(args.folder / f"q-{i}.json", row)
            return i, row

        progress(dict(phase="query", completed=len(rows), total=len(selected)))
        with ThreadPoolExecutor(args.workers) as pool:
            futures = [pool.submit(query_one, i, q) for i, q in selected if i not in rows]
            for f in as_completed(futures):
                i, row = f.result()
                rows[i] = row
                progress(
                    dict(
                        phase="query",
                        completed=len(rows),
                        total=len(selected),
                        charged=model.counts["charged"],
                    )
                )
        report = dict(
            **summarize(list(rows.values())),
            usage=dict(model.counts),
            build=read(args.folder / "build.json"),
            vector_errors=meter.errors,
        )
        write(args.folder / "report.json", report)
        progress(dict(phase="complete", completed=len(rows), total=len(selected), report=report))
    finally:
        graph.shutdown()


if __name__ == "__main__":
    main()
