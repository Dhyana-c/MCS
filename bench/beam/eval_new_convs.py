"""High-concurrency paired evaluation of metacognition on held-out BEAM conversations.

Security:
- Requires explicit ``MCS_API_KEY`` environment variable; never reads `.env` or transcripts.
- Builds isolated DBs strictly under ``--out`` and leaves existing benchmark outputs untouched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from bench.beam.ablation import _is_trusted_user_turn, _mk_model
from bench.beam.beam_eval import (
    TIER_FILES,
    _healthcheck_meter,
    _usage_tokens,
    load_conversation,
    run_build,
)
from bench.beam.official_judge import _rubric_prompt, run_rubric_judge
from bench.read_coverage import audit_reads
from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget, request_scope
from mcs_agent.answerer import (
    AnswerInput,
    AnswerResult,
    GraphPreferenceProvider,
)
from mcs_agent.focus import fit_final_payload
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.llms import bounded_chat
from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import ToolsetConfig

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "bench" / "beam" / "data"
DEFAULT_OUT = ROOT / "bench" / "beam" / "outputs" / "metacognition-new-convs-20261227"
DEFAULT_PROMPTS = DATA_DIR / "upstream-b2da22e" / "prompts.py"
DEFAULT_SUITES = ("100K:18", "500K:23", "1M:19")


def _parse_suite(spec: str) -> tuple[str, int]:
    tier, idx = spec.split(":", 1)
    if tier not in TIER_FILES:
        raise ValueError(f"Unknown tier {tier!r}; expected one of {tuple(TIER_FILES)}")
    return tier, int(idx)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _ensure_layers(db_path: Path, suite_dir: Path, *, model_name: str, base_url: str, meter, cap: int) -> dict:
    marker = db_path.with_suffix(".derived.json")
    if marker.exists():
        return json.loads(marker.read_text("utf-8"))
    lm = _mk_model(
        suite_dir / "layer_usage",
        model=model_name,
        base_url=base_url,
        thinking="disabled",
        cap=cap,
        window=48000,
        output=2048,
    )
    g = Graph(
        str(db_path),
        llm=lm,
        embedding=meter,
        budget=RequestBudget(window=48000, strict=False, output=2048),
    )
    try:
        rules_info = g.build_rules(source_filter=_is_trusted_user_turn, model_fp=model_name)
        cp_info = g.build_checkpoints(
            chunk_batch_chars=28000,
            max_span_chars=120000,
            model_fp=model_name,
        )
        cps = g.checkpoints()
        info = {
            "rules": rules_info,
            "rules_active": len(g.rules()),
            "checkpoints": cp_info,
            "checkpoint_count": len(cps),
            "checkpoint_items": sum(len(c.get("items") or []) for c in cps),
            "usage": dict(lm.counts),
        }
    finally:
        g.shutdown()
    marker.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return info


def run_suite(spec: str, out_root: Path, args, prompt_template: str) -> dict:
    tier, idx = _parse_suite(spec)
    suite_name = f"{tier}_idx{idx}"
    suite_dir = out_root / suite_name
    suite_dir.mkdir(parents=True, exist_ok=True)
    conv = load_conversation(DATA_DIR / TIER_FILES[tier], idx)
    if args.max_questions:
        conv = {**conv, "questions": conv["questions"][: args.max_questions]}
    print(
        f"[{suite_name}] id={conv['conversation_id']} cat={conv['category']!r} "
        f"turns={conv['total_turns']} chars={conv['total_chars']} qs={len(conv['questions'])}",
        flush=True,
    )

    build_dir = suite_dir / "mcs_build"
    db_path = build_dir / "graph.db"
    if not (build_dir / "report.json").exists():
        b_args = SimpleNamespace(
            model=args.model,
            base_url=args.base_url,
            window=50000,
            chunk_chars=2400,
            auto_split=True,
            bind_speakers=True,
            build_workers=args.build_workers,
            resolve_workers=args.resolve_workers,
            build_cap=args.build_cap,
            resume=True,
            temperature=None,
        )
        run_build(conv, build_dir, b_args)
    meter = _healthcheck_meter()
    layers = _ensure_layers(
        db_path,
        suite_dir,
        model_name=args.model,
        base_url=args.base_url,
        meter=meter,
        cap=args.layer_cap,
    )
    print(f"[{suite_name}] layers ready: {layers}", flush=True)

    budget = RequestBudget(window=50000, strict=False, output=4096)
    ans_budget = RequestBudget(window=80000, strict=False, output=16384)
    tools = ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS))
    search_model = _mk_model(
        suite_dir / "search_usage",
        model=args.model,
        base_url=args.base_url,
        thinking="disabled",
        cap=args.search_cap,
        window=50000,
    )
    ans_model = _mk_model(
        suite_dir / "ans_usage",
        model=args.model,
        base_url=args.base_url,
        thinking="enabled",
        cap=args.ans_cap,
        window=80000,
        output=16384,
    )

    arms = ("control", "trial")
    for arm in (*arms, "meta"):
        (suite_dir / arm).mkdir(parents=True, exist_ok=True)
    if args.noise_repeats > 0:
        for k in range(args.noise_repeats):
            (suite_dir / f"noise_{k}").mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as _db:
        locations = {
            sid: (oid, pos)
            for sid, oid, pos in _db.execute("SELECT source, original, pos FROM source_locations")
        }

    def run_arm(q: dict, arm: str, *, metacognition: bool) -> dict:
        out_f = suite_dir / arm / f"{q['id']}.json"
        if out_f.exists():
            return json.loads(out_f.read_text("utf-8"))
        captured: dict = {}

        def cap_ans(payload: AnswerInput):
            captured["payload"] = payload
            return AnswerResult(text="[captured]", trace=None)

        cap_ans.manages_budget = True
        g = Graph(str(db_path), readonly=True, embedding=meter, budget=budget, citation_memory=False)
        traces = []
        t0 = time.monotonic()
        try:
            agent = MemoryAgent(
                g,
                search_model,
                tools=tools,
                request_budget=budget,
                max_turns=12,
                answerer=cap_ans,
                preference_provider=GraphPreferenceProvider(g),
                checkpoint_mode="final",
                metacognition=metacognition,
                on_trace=traces.append,
            )
            agent.chat(q["question"])
        finally:
            g.shutdown()
        tr = traces[0]
        payload = captured["payload"]
        _, msgs, _ = fit_final_payload(payload, ans_budget)
        with request_scope(ans_budget):
            resp = bounded_chat(ans_model, msgs, [], ans_budget)
        ctx_obj = json.loads(payload.context) if payload.context else {}
        obs = tr.observations or {}
        rc = audit_reads(obs, locations)
        foci = {v.get("focus") for v in obs.values() if isinstance(v, dict) and v.get("focus")}
        rec = {
            "id": q["id"],
            "ability": q["ability"],
            "question": q["question"],
            "arm": arm,
            "metacognition": metacognition,
            "reply": (resp.content or "").strip(),
            "search_tokens": sum(_usage_tokens(c.token_usage) for c in tr.llm_calls),
            "ans_tokens": _usage_tokens(resp.trace.token_usage) if resp.trace else 0,
            "reasoning_tokens": int(getattr(resp.trace.token_usage, "reasoning_tokens", 0) or 0)
            if resp.trace
            else 0,
            "seconds": round(time.monotonic() - t0, 1),
            "termination": tr.termination,
            "llm_calls": len(tr.llm_calls),
            "tools": [t.tool_name for t in tr.tool_calls],
            "prefs_count": len(payload.preferences),
            "conclusions_nonempty": bool(ctx_obj.get("conclusions")),
            "multi_focus": len(foci) > 1 or bool(ctx_obj.get("other_focus")),
            "presented_refs": (ctx_obj.get("coverage") or {}).get("presented_refs", 0),
            "verified_refs": (ctx_obj.get("coverage") or {}).get("verified_refs", 0),
            "dup_read_streak_events": sum(1 for e in tr.context_events if e.kind == "dup_read_streak"),
            "reads": rc["reads"],
            "new_reads": rc["new"],
            "earlier_turn_dup": rc["earlier_turn"],
            "same_turn_dup": rc["same_turn"],
            "dup_only_read_turns": rc["duplicate_only_read_turns"],
            "messages_sha": _sha(json.dumps(msgs, ensure_ascii=False)),
        }
        rec["tokens"] = rec["search_tokens"] + rec["ans_tokens"]
        out_f.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

        if arm == "control" and args.noise_repeats > 0:
            for k in range(args.noise_repeats):
                nf = suite_dir / f"noise_{k}" / f"{q['id']}.json"
                if nf.exists():
                    continue
                with request_scope(ans_budget):
                    nr = bounded_chat(ans_model, msgs, [], ans_budget)
                nf.write_text(
                    json.dumps(
                        {
                            "id": q["id"],
                            "ability": q["ability"],
                            "question": q["question"],
                            "reply": (nr.content or "").strip(),
                            "ans_tokens": _usage_tokens(nr.trace.token_usage) if nr.trace else 0,
                            "messages_sha": rec["messages_sha"],
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
        return rec

    def run_pair(q: dict) -> dict:
        c = run_arm(q, "control", metacognition=False)
        t = run_arm(q, "trial", metacognition=True)
        meta = {"id": q["id"], "ability": q["ability"], "control_tok": c["tokens"], "trial_tok": t["tokens"]}
        (suite_dir / "meta" / f"{q['id']}.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(
            f"[{suite_name}] {q['id']} ({q['ability']}) tok={c['tokens']}->{t['tokens']} "
            f"dup={c['earlier_turn_dup']}->{t['earlier_turn_dup']} "
            f"ver={t['verified_refs']} conc={int(t['conclusions_nonempty'])}",
            flush=True,
        )
        return {"control": c, "trial": t}

    pairs = []
    with ThreadPoolExecutor(max_workers=args.qa_workers) as pool:
        for fut in as_completed([pool.submit(run_pair, q) for q in conv["questions"]]):
            pairs.append(fut.result())

    judge_runs = {arm: suite_dir / arm for arm in arms}
    for k in range(args.noise_repeats):
        judge_runs[f"noise_{k}"] = suite_dir / f"noise_{k}"
    j_rep = run_rubric_judge(
        conv,
        judge_runs,
        suite_dir / "rubric_judge",
        prompt=prompt_template,
        model_name=args.model,
        base_url=args.base_url,
        cap=args.judge_cap,
        workers=args.judge_workers,
        ordering=False,
    )
    eff = {}
    for arm in arms:
        rows = [p[arm] for p in pairs]
        eff[arm] = {
            "avg_tokens": round(statistics.mean(r["tokens"] for r in rows), 1),
            "avg_search_tokens": round(statistics.mean(r["search_tokens"] for r in rows), 1),
            "avg_ans_tokens": round(statistics.mean(r["ans_tokens"] for r in rows), 1),
            "avg_llm_calls": round(statistics.mean(r["llm_calls"] for r in rows), 2),
            "search": sum(r["tools"].count("search") for r in rows),
            "read_source": sum(r["tools"].count("read_source") for r in rows),
            "restore": sum(r["tools"].count("restore") for r in rows),
            "reads": sum(r["reads"] for r in rows),
            "new_reads": sum(r["new_reads"] for r in rows),
            "earlier_turn_dup": sum(r["earlier_turn_dup"] for r in rows),
            "same_turn_dup": sum(r["same_turn_dup"] for r in rows),
            "dup_only_read_turns": sum(r["dup_only_read_turns"] for r in rows),
            "verified_refs_sum": sum(r["verified_refs"] for r in rows),
            "conclusions_nonempty": sum(int(r["conclusions_nonempty"]) for r in rows),
            "multi_focus": sum(int(r["multi_focus"]) for r in rows),
            "dup_streak_events": sum(r["dup_read_streak_events"] for r in rows),
        }
    summary = {
        "suite": suite_name,
        "conversation_id": conv["conversation_id"],
        "category": conv["category"],
        "title": conv["title"],
        "layers": layers,
        "efficiency": eff,
        "rubric": {k: {m: v[m] for m in ("llm_judge_score", "n")} for k, v in j_rep["results"].items()},
    }
    (suite_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== [{suite_name}] ===", {k: round(v["llm_judge_score"] * 100, 2) for k, v in j_rep["results"].items()}, flush=True)
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suites", nargs="+", default=list(DEFAULT_SUITES))
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--prompts", type=Path, default=DEFAULT_PROMPTS)
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--build-workers", type=int, default=12)
    p.add_argument("--resolve-workers", type=int, default=4)
    p.add_argument("--qa-workers", type=int, default=12)
    p.add_argument("--judge-workers", type=int, default=16)
    p.add_argument("--build-cap", type=int, default=12_000_000)
    p.add_argument("--layer-cap", type=int, default=8_000_000)
    p.add_argument("--search-cap", type=int, default=10_000_000)
    p.add_argument("--ans-cap", type=int, default=5_000_000)
    p.add_argument("--judge-cap", type=int, default=3_000_000)
    p.add_argument("--noise-repeats", type=int, default=0, help="Extra identical control answers for noise floor")
    p.add_argument("--max-questions", type=int, default=None)
    args = p.parse_args()

    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")
    prompt_template = _rubric_prompt(args.prompts)
    args.out.mkdir(parents=True, exist_ok=True)
    results = {}
    with ThreadPoolExecutor(max_workers=len(args.suites)) as pool:
        futs = {pool.submit(run_suite, s, args.out, args, prompt_template): s for s in args.suites}
        for fut in as_completed(futs):
            k = futs[fut]
            results[k] = fut.result()
    (args.out / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== NEW CONVS METACOGNITION EVAL COMPLETE ===", flush=True)


if __name__ == "__main__":
    main()
