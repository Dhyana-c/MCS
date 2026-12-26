"""Fixed, blinded LLM-as-a-Judge evaluator for saved LoCoMo QA runs.

Evaluates multiple run directories on the exact same question IDs without
revealing which graph or pipeline produced each answer. Records strict binary
``correct`` (0/1), ``verdict`` (``CORRECT`` / ``PARTIAL`` / ``WRONG``), and a
short justification per question so scores remain auditable.

Note: Judge scores evaluate semantic equivalence against the dataset gold
answer and are reported separately from official token-F1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean
from types import SimpleNamespace

from bench.locomo.native_eval import DEFAULT_DATA
from bench.multihop_rag.full_eval import CappedModel
from bench.multihop_rag.official_probe import run_lock
from mcs.core.checkpoint import read, write

JUDGE_SYSTEM = """You are a strict, impartial grader for a long-term conversational memory benchmark (LoCoMo).
Grade whether the candidate answer semantically answers the question correctly compared to the gold answer.

Return ONLY a JSON object:
{"verdict":"CORRECT"|"PARTIAL"|"WRONG","correct":0|1,"reason":"one concise sentence"}

Rules:
- Category 1-4 (standard QA):
  - Mark CORRECT (correct=1) if the candidate clearly states the essential facts matching the gold answer (different wording, date format such as "14 July 2023" vs "The Friday before 15 July 2023", or "roughly 10 years ago (2013)" vs "10 years ago" all count as CORRECT). Extra truthful supporting details or cautious caveats do NOT fail the answer IF the core gold answer is stated cleanly and accurately.
  - Mark PARTIAL (correct=0) if the candidate misses an important required element of the gold answer (e.g., lists "at least 3" when gold is "3" without committing, hits only part of a multi-item gold answer, or mixes in wrong/unverified guesses that materially obscure the gold answer).
  - Mark WRONG (correct=0) if the candidate contradicts the gold answer, refuses to answer when the gold answer is supported ("No information available" for non-adversarial questions), or answers with the wrong fact/person/entity.
- Category 5 (adversarial / false-premise QA):
  - The question attributes an event/fact from the wrong person or asks something unsupported by the conversation. `adversarial_answer` is the FALSE/TRAP answer.
  - Mark CORRECT (correct=1) if the candidate clearly rejects the false premise or states no information is available (pointing out who actually did it is also CORRECT).
  - Mark WRONG (correct=0) if the candidate accepts the false premise and outputs the trap answer.
"""


def parse_verdict(raw: str) -> dict:
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    obj = json.loads(text)
    verdict = str(obj.get("verdict", "")).upper().strip()
    if verdict not in {"CORRECT", "PARTIAL", "WRONG"}:
        raise ValueError(f"Invalid verdict: {verdict!r}")
    correct = 1 if verdict == "CORRECT" else 0
    return {
        "verdict": verdict,
        "correct": correct,
        "reason": str(obj.get("reason") or "").strip(),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--run", action="append", required=True, help="label=path/to/qa_dir")
    p.add_argument("--data", type=Path, default=DEFAULT_DATA)
    p.add_argument("--sample", default="conv-26")
    p.add_argument("--field", choices=("raw_reply", "reply"), default="raw_reply")
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--cap", type=int, default=500_000)
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args()
    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        run(args)


def run(args):
    runs = []
    for spec in args.run:
        label, path_str = spec.split("=", 1)
        runs.append((label.strip(), Path(path_str.strip())))
    record = next(
        d for d in json.loads(args.data.read_bytes()) if d["sample_id"] == args.sample
    )
    qa = record["qa"]

    # Collect common question IDs across all supplied runs.
    id_sets = [{int(p.stem.split("-")[1]) for p in d.glob("q-*.json")} for _, d in runs]
    qids = sorted(set.intersection(*id_sets))
    if not qids:
        raise ValueError("No overlapping q-*.json IDs across runs")

    config = dict(
        sample=args.sample,
        runs=[{"label": label, "path": str(d.resolve())} for label, d in runs],
        qids=qids,
        field=args.field,
        model=args.model,
        base_url=args.base_url,
        temperature=args.temperature,
        cap=args.cap,
        judge_sha=hashlib.sha256(JUDGE_SYSTEM.encode()).hexdigest(),
    )
    write(args.folder / "config.json", config)

    model = CappedModel(
        SimpleNamespace(
            model=args.model,
            base_url=args.base_url,
            temperature=args.temperature,
            folder=args.folder,
            cap=args.cap,
            window=16000,
        )
    )
    rng = random.Random(args.seed)
    tasks = []
    for qid in qids:
        qobj = qa[qid]
        order = list(runs)
        rng.shuffle(order)
        for label, rdir in order:
            row = read(rdir / f"q-{qid}.json")
            candidate = row.get(args.field) or row.get("reply") or ""
            tasks.append((label, qid, qobj, candidate, row["score"]))

    results: dict[str, dict[int, dict]] = {label: {} for label, _ in runs}

    def grade_one(task):
        label, qid, qobj, candidate, f1 = task
        user_payload = {
            "category": qobj["category"],
            "question": qobj["question"],
            "gold_answer": qobj.get("answer"),
            "adversarial_trap_answer": qobj.get("adversarial_answer"),
            "candidate_answer": candidate,
        }
        messages = [
            {"role": "system", "content": JUDGE_SYSTEM},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        last_err = None
        for _ in range(3):
            try:
                resp = model.chat(messages, [])
                verdict = parse_verdict(resp.content or "")
                return label, qid, {**verdict, "official_f1": f1}
            except Exception as exc:
                last_err = exc
                messages.append(
                    {
                        "role": "user",
                        "content": f"Invalid JSON ({exc}). Return ONLY the JSON object.",
                    }
                )
        return (
            label,
            qid,
            {
                "verdict": "ERROR",
                "correct": 0,
                "reason": f"judge_error: {type(last_err).__name__}: {last_err}"[:200],
                "official_f1": f1,
            },
        )

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(grade_one, t) for t in tasks]
        for fut in as_completed(futures):
            try:
                label, qid, verdict = fut.result()
            except Exception as exc:
                raise RuntimeError(f"Unexpected judge worker failure: {exc}") from exc
            results[label][qid] = verdict

    summary = {}
    for label, _ in runs:
        rows = [results[label][qid] for qid in qids]
        by_cat = {}
        for c in range(1, 6):
            sub = [results[label][qid] for qid in qids if qa[qid]["category"] == c]
            if sub:
                valid_sub = [r for r in sub if r["verdict"] != "ERROR"]
                by_cat[str(c)] = {
                    "n": len(sub),
                    "errors": len(sub) - len(valid_sub),
                    "accuracy": mean(r["correct"] for r in valid_sub) if valid_sub else 0.0,
                    "counts": dict(Counter(r["verdict"] for r in sub)),
                    "official_f1": mean(r["official_f1"] for r in sub),
                }
        errors = sum(1 for r in rows if r["verdict"] == "ERROR")
        valid_rows = [r for r in rows if r["verdict"] != "ERROR"]
        valid_non_adv = [
            results[label][qid]
            for qid in qids
            if qa[qid]["category"] != 5 and results[label][qid]["verdict"] != "ERROR"
        ]
        summary[label] = {
            "n": len(rows),
            "errors": errors,
            "accuracy": mean(r["correct"] for r in valid_rows) if valid_rows else 0.0,
            "non_adv_accuracy": mean(r["correct"] for r in valid_non_adv) if valid_non_adv else 0.0,
            "counts": dict(Counter(r["verdict"] for r in rows)),
            "official_f1": mean(r["official_f1"] for r in rows),
            "categories": by_cat,
        }

    report = {
        "config": config,
        "seconds": round(time.monotonic() - started, 2),
        "usage": dict(model.counts),
        "summary": summary,
        "per_question": {
            str(qid): {
                "category": qa[qid]["category"],
                "question": qa[qid]["question"],
                "gold": qa[qid].get("answer") or qa[qid].get("adversarial_answer"),
                "verdicts": {label: results[label][qid] for label, _ in runs},
            }
            for qid in qids
        },
    }
    write(args.folder / "report.json", report)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
