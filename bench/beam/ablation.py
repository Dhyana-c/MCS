"""Formal, reproducible BEAM ablation runner (v18: rules + structured checkpoints + nav_verify).

Security:
- Requires explicit ``MCS_API_KEY`` environment variable; never reads transcripts or saves keys.
- Uses ``dataclasses.replace`` when forking paired ``AnswerInput`` so ``preferences`` stay intact.
- Works strictly on DB copies; never mutates original benchmark build directories.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import shutil
import sqlite3
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from bench.beam.beam_eval import (
    BeamCappedModel,
    _healthcheck_meter,
    _usage_tokens,
    load_conversation,
)
from bench.beam.official_judge import run_official_judge
from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget, request_scope
from mcs_agent.answerer import (
    AnswerInput,
    AnswerResult,
    GraphPreferenceProvider,
    build_answer_messages,
)
from mcs_agent.graph_tools import DEFAULT_NATIVE_READ_TOOLS
from mcs_agent.llms import bounded_chat
from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import ToolsetConfig

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "bench" / "beam" / "data"
BEAM_OUT = ROOT / "bench" / "beam" / "outputs"


def _is_trusted_user_turn(doc_body: str, quote: str, _fact: str) -> bool:
    """Dialogue-adapter trust boundary: allow only quotes located inside a User turn."""
    if not quote or not doc_body:
        return False
    pos = doc_body.find(quote[:80])
    if pos < 0:
        pos = doc_body.lower().find(quote[:80].lower())
    if pos < 0:
        return False
    # Inspect the nearest preceding turn speaker marker.
    prefix = doc_body[: pos + 1]
    last_user = max(prefix.rfind("User:"), prefix.rfind("] User:"))
    last_asst = max(prefix.rfind("Assistant:"), prefix.rfind("] Assistant:"))
    return last_user >= 0 and last_user > last_asst


def _strip_checkpoints(context: str) -> str:
    if not context:
        return context
    try:
        obj = json.loads(context)
    except ValueError:
        return context
    if isinstance(obj, dict) and "derived_checkpoints" in obj:
        return json.dumps(
            {k: v for k, v in obj.items() if k != "derived_checkpoints"},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return context


def _mk_model(
    folder: Path,
    *,
    model: str,
    base_url: str,
    thinking: str,
    cap: int,
    window: int,
    output: int = 4096,
) -> BeamCappedModel:
    folder.mkdir(parents=True, exist_ok=True)
    return BeamCappedModel(
        SimpleNamespace(
            model=model,
            base_url=base_url,
            folder=folder,
            cap=cap,
            window=window,
            output=output,
            thinking=thinking,
            temperature=0.0,
        ),
        resume=True,
    )


def _summaries_sha(db_path: Path) -> str:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT id, scope, label, content, covers_json FROM summaries ORDER BY id"
        ).fetchall()
    finally:
        con.close()
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _prepare_derived_layers(
    src_db: Path,
    dst_db: Path,
    *,
    model_name: str,
    base_url: str,
    meter,
    usage_dir: Path,
    rebuild_checkpoints: bool,
    build_rules: bool,
    cap: int,
) -> dict:
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    if not dst_db.exists():
        shutil.copy2(src_db, dst_db)
    # Per-DB sidecar metadata prevents flat_rules.db and struct_rules.db from aliasing.
    meta_file = dst_db.with_suffix(".derived.json")
    if meta_file.exists():
        cached = json.loads(meta_file.read_text("utf-8"))
        if cached.get("summaries_sha") == _summaries_sha(dst_db) and (
            not rebuild_checkpoints or int(cached.get("checkpoint_items") or 0) > 0
        ):
            return cached
    lm = _mk_model(
        usage_dir,
        model=model_name,
        base_url=base_url,
        thinking="disabled",
        cap=cap,
        window=48000,
        output=2048,
    )
    g = Graph(
        str(dst_db),
        llm=lm,
        embedding=meter,
        budget=RequestBudget(window=48000, strict=False, output=2048),
    )
    info: dict = {}
    try:
        if build_rules:
            info["rules"] = g.build_rules(
                source_filter=_is_trusted_user_turn,
                model_fp=model_name,
            )
            info["rules_active"] = len(g.rules())
        if rebuild_checkpoints:
            info["checkpoints"] = g.build_checkpoints(
                chunk_batch_chars=28000,
                max_span_chars=120000,
                model_fp=model_name,
            )
            cps = g.checkpoints()
            info["checkpoint_count"] = len(cps)
            info["checkpoint_items"] = sum(len(c.get("items") or []) for c in cps)
            if info["checkpoint_items"] == 0:
                raise RuntimeError(
                    f"Structured checkpoint rebuild produced 0 items in {dst_db}"
                )
        info["usage"] = dict(lm.counts)
    finally:
        g.shutdown()
    info["summaries_sha"] = _summaries_sha(dst_db)
    meta_file.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return info


def run_suite(
    suite_name: str,
    parquet: Path,
    conv_index: int,
    flat_src_db: Path,
    out_dir: Path,
    *,
    model_name: str,
    base_url: str,
    workers: int = 6,
    layer_cap: int = 5_000_000,
    search_cap: int = 12_000_000,
    ans_cap: int = 5_000_000,
    judge_cap: int = 3_500_000,
) -> dict:
    conv = load_conversation(parquet, conv_index)
    out_dir.mkdir(parents=True, exist_ok=True)
    meter = _healthcheck_meter()

    # Copy 1: existing flat checkpoints + new derived standing rules (for A_base, B_rules).
    flat_db = out_dir / "dbs" / "flat_rules.db"
    flat_info = _prepare_derived_layers(
        flat_src_db,
        flat_db,
        model_name=model_name,
        base_url=base_url,
        meter=meter,
        usage_dir=out_dir / "layer_flat_usage",
        rebuild_checkpoints=False,
        build_rules=True,
        cap=layer_cap,
    )
    print(f"[v18 {suite_name}] flat+rules ready: {flat_info}", flush=True)

    # Copy 2: structured items[].sources checkpoints + standing rules (for C, D, E).
    struct_db = out_dir / "dbs" / "struct_rules.db"
    struct_info = _prepare_derived_layers(
        flat_db,
        struct_db,
        model_name=model_name,
        base_url=base_url,
        meter=meter,
        usage_dir=out_dir / "layer_struct_usage",
        rebuild_checkpoints=True,
        build_rules=False,
        cap=layer_cap,
    )
    print(f"[v18 {suite_name}] struct+rules ready: {struct_info}", flush=True)

    # Pre-flight assertion: structured DB must contain real items and differ from flat DB.
    if _summaries_sha(flat_db) == _summaries_sha(struct_db):
        raise RuntimeError(f"[{suite_name}] struct_rules.db identical to flat_rules.db")
    if int(struct_info.get("checkpoint_items") or 0) <= 0:
        raise RuntimeError(f"[{suite_name}] struct_rules.db has 0 structured checkpoint items")

    budget = RequestBudget(window=50000, strict=False, output=4096)
    ans_budget = RequestBudget(window=80000, strict=False, output=16384)
    tools = ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS))
    search_model = _mk_model(
        out_dir / "search_usage", model=model_name, base_url=base_url, thinking="disabled", cap=search_cap, window=50000
    )
    ans_model = _mk_model(
        out_dir / "ans_usage", model=model_name, base_url=base_url, thinking="enabled", cap=ans_cap, window=80000, output=16384
    )

    arms = ("A_base", "B_rules", "C_struct_cp", "D_both", "E_exact_nav_verify")
    for arm in (*arms, "meta"):
        (out_dir / arm).mkdir(parents=True, exist_ok=True)

    def run_q(q: dict) -> dict:
        qid = q["id"]
        meta_f = out_dir / "meta" / f"{qid}.json"
        if meta_f.exists() and all((out_dir / a / f"{qid}.json").exists() for a in arms):
            return json.loads(meta_f.read_text("utf-8"))

        def search_capture(db_path: Path, *, mode: str, with_prefs: bool):
            captured: dict = {}

            def cap_ans(payload: AnswerInput):
                captured["payload"] = payload
                return AnswerResult(text="[captured]", trace=None)

            cap_ans.manages_budget = True
            g = Graph(str(db_path), readonly=True, embedding=meter, budget=budget, citation_memory=False)
            traces = []
            try:
                pref_fn = GraphPreferenceProvider(g) if with_prefs else None
                agent = MemoryAgent(
                    g,
                    search_model,
                    tools=tools,
                    request_budget=budget,
                    max_turns=12,
                    answerer=cap_ans,
                    preference_provider=pref_fn,
                    checkpoint_mode=mode,
                    on_trace=traces.append,
                )
                agent.chat(q["question"])
            finally:
                g.shutdown()
            tr = traces[0]
            s_tok = sum(_usage_tokens(c.token_usage) for c in tr.llm_calls)
            return captured["payload"], s_tok, [t.tool_name for t in tr.tool_calls]

        def answer(arm: str, payload: AnswerInput, s_tok: int, tool_list: list[str]) -> dict:
            out_f = out_dir / arm / f"{qid}.json"
            if out_f.exists():
                return json.loads(out_f.read_text("utf-8"))
            msgs = build_answer_messages(payload)
            with request_scope(ans_budget):
                resp = bounded_chat(ans_model, msgs, [], ans_budget)
            rec = {
                "id": qid,
                "ability": q["ability"],
                "question": q["question"],
                "reply": (resp.content or "").strip(),
                "tokens": _usage_tokens(resp.trace.token_usage) if resp.trace else 0,
                "reasoning_tokens": int(getattr(resp.trace.token_usage, "reasoning_tokens", 0) or 0) if resp.trace else 0,
                "search_tokens": s_tok,
                "preferences_count": len(payload.preferences),
                "tools": tool_list,
            }
            out_f.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            return rec

        t0 = time.monotonic()
        # Shared search 1 (flat DB, mode='final', with_prefs=True): A drops prefs, B keeps prefs.
        a_exists = (out_dir / "A_base" / f"{qid}.json").exists()
        b_exists = (out_dir / "B_rules" / f"{qid}.json").exists()
        if a_exists and b_exists:
            rec_a = json.loads((out_dir / "A_base" / f"{qid}.json").read_text("utf-8"))
            rec_b = json.loads((out_dir / "B_rules" / f"{qid}.json").read_text("utf-8"))
            tok_ab = int(rec_a.get("search_tokens") or 0)
            tl_ab = list(rec_a.get("tools") or [])
            prefs_matched = int(rec_b.get("preferences_count") or 0)
        else:
            p_ab, tok_ab, tl_ab = search_capture(flat_db, mode="final", with_prefs=True)
            p_a = replace(p_ab, preferences=())
            rec_a = answer("A_base", p_a, tok_ab, tl_ab)
            rec_b = answer("B_rules", p_ab, tok_ab, tl_ab)
            prefs_matched = len(p_ab.preferences)

        # Shared search 2 (struct DB, mode='final', with_prefs=True): C drops prefs, D keeps prefs.
        c_exists = (out_dir / "C_struct_cp" / f"{qid}.json").exists()
        d_exists = (out_dir / "D_both" / f"{qid}.json").exists()
        if c_exists and d_exists:
            rec_c = json.loads((out_dir / "C_struct_cp" / f"{qid}.json").read_text("utf-8"))
            rec_d = json.loads((out_dir / "D_both" / f"{qid}.json").read_text("utf-8"))
            tok_cd = int(rec_c.get("search_tokens") or 0)
        else:
            p_cd, tok_cd, tl_cd = search_capture(struct_db, mode="final", with_prefs=True)
            p_c = replace(p_cd, preferences=())
            rec_c = answer("C_struct_cp", p_c, tok_cd, tl_cd)
            rec_d = answer("D_both", p_cd, tok_cd, tl_cd)

        # Search 3 (struct DB, exact-source nav_verify + rules).
        e_exists = (out_dir / "E_exact_nav_verify" / f"{qid}.json").exists()
        if e_exists:
            rec_e = json.loads((out_dir / "E_exact_nav_verify" / f"{qid}.json").read_text("utf-8"))
            tok_e = int(rec_e.get("search_tokens") or 0)
        else:
            p_e, tok_e, tl_e = search_capture(struct_db, mode="nav_verify", with_prefs=True)
            rec_e = answer("E_exact_nav_verify", p_e, tok_e, tl_e)

        meta = {
            "id": qid,
            "ability": q["ability"],
            "seconds": round(time.monotonic() - t0, 1),
            "prefs_matched": prefs_matched,
            "search_tokens": {"A/B": tok_ab, "C/D": tok_cd, "E": tok_e},
            "ans_tokens": {
                "A": rec_a["tokens"], "B": rec_b["tokens"], "C": rec_c["tokens"],
                "D": rec_d["tokens"], "E": rec_e["tokens"],
            },
            "tools": dict(collections.Counter(tl_ab)),
        }
        meta_f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            f"[v18 {suite_name}] {qid} ({q['ability']}) prefs={meta['prefs_matched']} "
            f"tok(AB/CD/E)={tok_ab}/{tok_cd}/{tok_e} dt={meta['seconds']}s",
            flush=True,
        )
        return meta

    metas = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(run_q, q) for q in conv["questions"]]):
            metas.append(fut.result())

    j_rep = run_official_judge(
        conv,
        {arm: out_dir / arm for arm in arms},
        out_dir / "official_judge",
        model_name=model_name,
        base_url=base_url,
        judge_cap=judge_cap,
        workers=min(8, max(2, workers)),
        seed=42,
        resume=True,
    )
    summary = {
        "suite": suite_name,
        "layers": {"flat": flat_info, "struct": struct_info},
        "efficiency": {
            "n": len(metas),
            "prefs_triggered_qs": sum(1 for m in metas if m["prefs_matched"] > 0),
            "avg_search_tokens": {
                k: round(statistics.mean(m["search_tokens"][k] for m in metas), 1)
                for k in ("A/B", "C/D", "E")
            },
            "avg_total_tokens": {
                "A_base": round(statistics.mean(m["search_tokens"]["A/B"] + m["ans_tokens"]["A"] for m in metas), 1),
                "B_rules": round(statistics.mean(m["search_tokens"]["A/B"] + m["ans_tokens"]["B"] for m in metas), 1),
                "C_struct_cp": round(statistics.mean(m["search_tokens"]["C/D"] + m["ans_tokens"]["C"] for m in metas), 1),
                "D_both": round(statistics.mean(m["search_tokens"]["C/D"] + m["ans_tokens"]["D"] for m in metas), 1),
                "E_exact_nav_verify": round(statistics.mean(m["search_tokens"]["E"] + m["ans_tokens"]["E"] for m in metas), 1),
            },
        },
        "official": j_rep["summary"],
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== [v18 {suite_name}] ===", {k: v["official_score"] for k, v in j_rep["summary"].items()}, flush=True)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=BEAM_OUT / "beam-v18-ablation")
    parser.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    parser.add_argument("--base-url", default="https://www.moyu.cn/v1")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")

    specs = [
        ("100K_idx17", DATA_DIR / "100K-00000-of-00001.parquet", 17, BEAM_OUT / "beam-100k-v14-checkpoints/idx17/graph.db"),
        ("500K_idx0", DATA_DIR / "500K-00000-of-00001.parquet", 0, BEAM_OUT / "beam-500k-v15-idx0/graph.db"),
        ("1M_idx0", DATA_DIR / "1M-00000-of-00001.parquet", 0, BEAM_OUT / "beam-1m-v15-idx0/graph.db"),
    ]
    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = {
            pool.submit(
                run_suite,
                name,
                pq,
                idx,
                src_db,
                args.out / name,
                model_name=args.model,
                base_url=args.base_url,
                workers=args.workers,
            ): name
            for name, pq, idx, src_db in specs
        }
        for fut in as_completed(futs):
            k = futs[fut]
            results[k] = fut.result()

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== v18 ABLATION COMPLETE ===", flush=True)
    for k, v in results.items():
        print(k, {a: s["official_score"] for a, s in v["official"].items()}, flush=True)


if __name__ == "__main__":
    main()
