"""Same-model Full-Context baseline for official LoCoMo conversations.

Feeds the entire timestamped conversation transcript directly to the model in
one call per question (no graph, no retrieval tools), using the exact same
``select_questions`` sampling and ``CappedModel`` metering as MCS runs so
blinded LLM-judge and token-cost comparisons remain apples-to-apples.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean
from types import SimpleNamespace

from bench.locomo.answer_format import FORMAT_ONLY_PROMPT, LoCoMoAnswerFormatter
from bench.locomo.native_eval import DEFAULT_DATA, official_score, select_questions, sessions
from bench.multihop_rag.full_eval import CappedModel
from bench.multihop_rag.official_probe import run_lock
from mcs import RequestBudget
from mcs.core.checkpoint import read, write

FC_SYSTEM = (
    "You are answering questions about a long multi-session conversation provided in full below. "
    "Answer accurately, directly, and concisely using ONLY facts supported by the conversation "
    "(including reasonable inferences when asked counterfactual/hypothetical questions). "
    "Preserve negations, dates (resolving relative dates from each session header timestamp), "
    "and exact speaker attribution. If a question asks about something with a false premise "
    "or absent information, clearly state 'No information available.' and briefly note the true speaker if relevant."
)


def transcript_for_record(record: dict) -> str:
    conv = record["conversation"]
    identities = {conv["speaker_a"]: "P1", conv["speaker_b"]: "P2"}
    header = (
        f"Conversation {record['sample_id']}, participants "
        f"P1={conv['speaker_a']}, P2={conv['speaker_b']}.\n\n"
    )
    chunks = []
    for doc_name, _, turns in sessions(record, speaker_identity=False):
        ts = conv[doc_name + "_date_time"]
        chunks.append(f"=== {doc_name} ({ts}) ===")
        for t in turns:
            line = f"[{ts}] Speaker {identities[t.speaker]} ({t.speaker}): {t.text}"
            if t.caption:
                line += f" [shared image: {t.caption}]"
            chunks.append(line)
    return header + "\n".join(chunks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--data", type=Path, default=DEFAULT_DATA)
    p.add_argument("--sample", required=True)
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--exclude-adversarial", action="store_true")
    p.add_argument("--answer-format", choices=("default", "postprocess"), default="default")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--thinking", choices=("disabled", "enabled"), default="disabled")
    p.add_argument("--cap", type=int, default=2_000_000)
    args = p.parse_args()
    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        run(args)


def run(args):
    raw = args.data.read_bytes()
    record = next(d for d in json.loads(raw) if d["sample_id"] == args.sample)
    transcript = transcript_for_record(record)
    selected = select_questions(
        record, args.count, args.seed, exclude_adversarial=args.exclude_adversarial
    )
    config = dict(
        data_sha=hashlib.sha256(raw).hexdigest(),
        runner=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        answer_format=args.answer_format,
        answer_prompt=FORMAT_ONLY_PROMPT if args.answer_format == "postprocess" else None,
        sample=args.sample,
        ids=[i for i, _ in selected],
        transcript_chars=len(transcript),
        model=args.model,
        base_url=args.base_url,
        thinking=args.thinking,
        cap=args.cap,
        system_sha=hashlib.sha256(FC_SYSTEM.encode()).hexdigest(),
    )
    manifest = args.folder / "config.json"
    if manifest.exists():
        if read(manifest) != config:
            raise ValueError("Full-context resume requires the same data, code and configuration")
    elif any(args.folder.glob("q-*.json")):
        raise ValueError("Cannot reuse answers without a manifest")
    else:
        write(manifest, config)

    model = CappedModel(
        SimpleNamespace(
            model=args.model,
            base_url=args.base_url,
            folder=args.folder,
            cap=args.cap,
            thinking=args.thinking,
            window=64000,
        )
    )
    formatter = (
        LoCoMoAnswerFormatter(model, RequestBudget(window=16000, strict=False, output=1024))
        if args.answer_format == "postprocess" else None
    )
    rows = {}
    for i, _q in selected:
        p = args.folder / f"q-{i}.json"
        if p.exists():
            rows[i] = read(p)

    def ask_one(i, q):
        t0 = time.monotonic()
        messages = [
            {"role": "system", "content": FC_SYSTEM},
            {"role": "user", "content": f"{transcript}\n\nQuestion: {q['question']}"},
        ]
        resp = model.chat(messages, [])
        reply = resp.content or ""
        usage = resp.trace.token_usage if resp.trace else None
        tok = (usage.prompt_tokens or 0) + (usage.completion_tokens or 0) if usage else 0
        formatted, fmt_tok = formatter(q["question"], reply) if formatter else (reply, 0)
        row = {
            "id": i,
            "question": q["question"],
            "category": q["category"],
            "raw_reply": reply,
            "reply": formatted,
            "score": official_score(formatted, q),
            "tokens": tok + fmt_tok,
            "format_tokens": fmt_tok,
            "seconds": time.monotonic() - t0,
        }
        write(args.folder / f"q-{i}.json", row)
        return i, row

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(ask_one, i, q) for i, q in selected if i not in rows]
        for f in as_completed(futs):
            i, row = f.result()
            rows[i] = row

    all_rows = list(rows.values())
    report = {
        "config": config,
        "overall": {
            "n": len(all_rows),
            "official_score": mean(r["score"] for r in all_rows),
            "average_tokens": mean(r["tokens"] for r in all_rows),
            "average_seconds": mean(r["seconds"] for r in all_rows),
        },
        "usage": dict(model.counts),
    }
    write(args.folder / "report.json", report)
    print(json.dumps(report["overall"], indent=2), flush=True)


if __name__ == "__main__":
    main()
