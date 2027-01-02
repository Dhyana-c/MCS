"""Formal, reproducible BEAM ablation runner (paired rules, structured checkpoints and navigation).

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
import re
import sqlite3
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

from bench.beam.beam_eval import (
    BeamCappedModel,
    _check_or_write_manifest,
    _healthcheck_meter,
    _usage_tokens,
    load_conversation,
)
from bench.beam.official_judge import run_official_judge
from mcs.core.checkpoint import read, write
from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget, request_scope
from mcs_agent.answerer import (
    AnswerInput,
    AnswerResult,
    GraphPreferenceProvider,
    build_answer_messages,
)
from mcs_agent.focus import fit_final_payload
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
    # Ambiguous repeated quotations and spans crossing speakers are untrusted.
    pos = doc_body.find(quote)
    if pos < 0 or doc_body.find(quote, pos + 1) >= 0:
        return False
    marker = re.compile(r"(?m)^(?:\[Time Anchor: [^\n]*?\] )?\[Turn \d+\] (\w+):")
    turns = list(marker.finditer(doc_body))
    return any(
        turn[1] == "User"
        and turn.start() <= pos
        and pos + len(quote) <= (turns[i + 1].start() if i + 1 < len(turns) else len(doc_body))
        for i, turn in enumerate(turns)
    )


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


def _fingerprint(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _source_sha(db: Path) -> str:
    # Include any committed WAL pages. The benchmark source must be quiescent.
    digest = hashlib.sha256()
    for path in (db, db.with_name(db.name + "-wal")):
        if path != db and not path.exists():
            continue
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _code_sha() -> str:
    files = [Path(__file__), Path(__file__).with_name("beam_eval.py")]
    for folder in ("mcs", "mcs_agent"):
        files.extend(sorted((ROOT / folder).rglob("*.py")))
    return _fingerprint(
        [(str(p.relative_to(ROOT)), hashlib.sha256(p.read_bytes()).hexdigest()) for p in files]
    )


def _usage_snapshot(folder):
    stages = (
        "layer_flat_usage",
        "layer_struct_usage",
        "search_usage",
        "ans_usage",
        "official_judge",
    )
    rows = {}
    for stage in stages:
        path = folder / stage / "usage.json"
        counts = read(path) if path.exists() else {}
        rows[stage] = {
            "charged": counts.get("charged", 0),
            "reported": sum(v for k, v in counts.items() if k.endswith(("_input", "_output"))),
        }
    return rows


def _cached(path):
    try:
        obj = read(path)
        return obj if isinstance(obj, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _run_group(
    folder, q, arms, identity, capture, generate, *, repeat_control=False, fit_budget=None
):
    """Commit search input first. A partial resume never pairs two different searches."""
    name = "-".join(a[0] for a in arms)
    path = folder / "inputs" / name / f"{q['id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    key = _fingerprint([identity, q["id"], q["question"], name])
    saved = _cached(path)
    if (
        saved.get("key") != key
        or not saved.get("snapshot")
        or saved.get("search_sha") != _fingerprint(saved["snapshot"])
    ):
        payload, trace = capture()
        if payload.question != q["question"]:
            raise ValueError("Captured search input belongs to another question")
        snapshot = {"payload": asdict(payload), "trace": trace}
        saved = {"key": key, "snapshot": snapshot, "search_sha": _fingerprint(snapshot)}
        write(path, saved)
    raw = saved["snapshot"]["payload"]
    trace = saved["snapshot"]["trace"]
    payload = AnswerInput(**{**raw, "preferences": tuple(raw["preferences"])})
    records = {}
    for arm in arms:
        current = replace(payload, preferences=()) if arm in ("A_base", "C_struct_cp") else payload
        if arm == "E_exact_nav_verify":
            current = replace(current, context=_strip_checkpoints(current.context))
        if fit_budget is not None:
            current, messages, _ = fit_final_payload(current, fit_budget)
        else:
            messages = build_answer_messages(current)
        msg_sha = _fingerprint(messages)
        signature = _fingerprint([key, saved["search_sha"], msg_sha, arm, repeat_control])
        target = folder / arm / path.name
        first = next(iter(records.values()), None)
        if first and not repeat_control and msg_sha == first["messages_sha"]:
            record = {**first, "reused_from": arms[0], "signature": signature}
        else:
            record = _cached(target)
            if (
                record.get("signature") == signature
                and record.get("reply")
                and record.get("reply_sha") == _fingerprint(record["reply"])
            ):
                records[arm] = record
                continue
            result = generate(messages)
            if not result["reply"].strip():
                raise RuntimeError(f"Empty answer for {arm}/{q['id']}")
            record = {
                "id": q["id"],
                "ability": q["ability"],
                "question": q["question"],
                "search_sha": saved["search_sha"],
                "messages_sha": msg_sha,
                "signature": signature,
                "search_tokens": trace["tokens"],
                "tools": trace["tools"],
                "preferences_count": len(current.preferences),
                "reply_sha": _fingerprint(result["reply"]),
                **result,
            }
        target.parent.mkdir(parents=True, exist_ok=True)
        write(target, record)
        records[arm] = record
    return records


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
    # Recreate incomplete copies from the same immutable input on resume.
    # Per-DB sidecar metadata prevents flat_rules.db and struct_rules.db from aliasing.
    meta_file = dst_db.with_suffix(".derived.json")
    if meta_file.exists() and dst_db.exists():
        cached = json.loads(meta_file.read_text("utf-8"))
        if cached.get("summaries_sha") == _summaries_sha(dst_db) and (
            not rebuild_checkpoints or int(cached.get("checkpoint_items") or 0) > 0
        ):
            return cached
    source = sqlite3.connect(src_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        dest = sqlite3.connect(dst_db)
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()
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
                raise RuntimeError(f"Structured checkpoint rebuild produced 0 items in {dst_db}")
        info["usage"] = dict(lm.counts)
    finally:
        g.shutdown()
    info["summaries_sha"] = _summaries_sha(dst_db)
    write(meta_file, info)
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
    repeat_control: bool = False,
    existing_layers: Path | None = None,
    max_questions: int | None = None,
) -> dict:
    conv = load_conversation(parquet, conv_index)
    out_dir.mkdir(parents=True, exist_ok=True)
    meter = _healthcheck_meter()

    before = _usage_snapshot(out_dir)
    manifest = {
        "schema": 2,
        "suite": suite_name,
        "conversation": conv["conversation_id"],
        "questions_sha": _fingerprint(conv["questions"]),
        "code_sha": _code_sha(),
        "source_sha": _source_sha(flat_src_db)
        if existing_layers is None
        else {k: _source_sha(existing_layers / f"{k}_rules.db") for k in ("flat", "struct")},
        "model": model_name,
        "endpoint_sha": _fingerprint(base_url),
        "embedding": meter.fingerprint,
        "repeat_control": repeat_control,
    }
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists() and any(out_dir.iterdir()):
        raise ValueError("Legacy output directory without manifest. Select a fresh --out.")
    _check_or_write_manifest(manifest_path, manifest, resume=True)
    if max_questions:
        conv["questions"] = conv["questions"][:max_questions]

    def prepare(name, source_db):
        if existing_layers:
            db = existing_layers / f"{name}_rules.db"
            info = read(db.with_suffix(".derived.json"))
            if info["summaries_sha"] != _summaries_sha(db):
                raise ValueError(f"Derived layer mismatch: {db}")
            return db, {**info, "reused": True}
        db = out_dir / "dbs" / f"{name}_rules.db"
        info = _prepare_derived_layers(
            source_db,
            db,
            model_name=model_name,
            base_url=base_url,
            meter=meter,
            usage_dir=out_dir / f"layer_{name}_usage",
            rebuild_checkpoints=name == "struct",
            build_rules=name == "flat",
            cap=layer_cap,
        )
        return db, info

    flat_db, flat_info = prepare("flat", flat_src_db)
    struct_db, struct_info = prepare("struct", flat_db)
    identity = _fingerprint([manifest, flat_info["summaries_sha"], struct_info["summaries_sha"]])
    # Pre-flight assertion: structured DB must contain real items and differ from flat DB.
    if _summaries_sha(flat_db) == _summaries_sha(struct_db):
        raise RuntimeError(f"[{suite_name}] struct_rules.db identical to flat_rules.db")
    if int(struct_info.get("checkpoint_items") or 0) <= 0:
        raise RuntimeError(f"[{suite_name}] struct_rules.db has 0 structured checkpoint items")

    budget = RequestBudget(window=50000, strict=False, output=4096)
    ans_budget = RequestBudget(window=80000, strict=False, output=16384)
    tools = ToolsetConfig(enabled=list(DEFAULT_NATIVE_READ_TOOLS))
    search_model = _mk_model(
        out_dir / "search_usage",
        model=model_name,
        base_url=base_url,
        thinking="disabled",
        cap=search_cap,
        window=50000,
    )
    ans_model = _mk_model(
        out_dir / "ans_usage",
        model=model_name,
        base_url=base_url,
        thinking="enabled",
        cap=ans_cap,
        window=80000,
        output=16384,
    )

    groups = (
        ("A/B", ("A_base", "B_rules"), flat_db, "final"),
        ("C/D", ("C_struct_cp", "D_both"), struct_db, "final"),
        ("E/F", ("E_exact_nav_verify", "F_nav_final"), struct_db, "both"),
    )
    arms = [arm for _, pair, _, _ in groups for arm in pair]
    for arm in (*arms, "meta"):
        (out_dir / arm).mkdir(parents=True, exist_ok=True)

    def run_q(q: dict) -> dict:
        qid = q["id"]
        meta_f = out_dir / "meta" / f"{qid}.json"

        def search_capture(db_path: Path, mode: str):
            matches = []
            captured: dict = {}

            def cap_ans(payload: AnswerInput):
                captured["payload"] = payload
                return AnswerResult(text="[captured]", trace=None)

            cap_ans.manages_budget = True
            g = Graph(
                str(db_path), readonly=True, embedding=meter, budget=budget, citation_memory=False
            )
            traces = []
            try:
                pref_fn = GraphPreferenceProvider(g, on_match=matches.append)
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
            if tr.termination == "error" or any(
                e.kind == "preference_failed" for e in tr.context_events
            ):
                raise RuntimeError(f"Search or preference lookup failed for {qid}")
            return captured["payload"], {
                "tokens": s_tok,
                "tools": [t.tool_name for t in tr.tool_calls],
                "calls": [asdict(t) for t in tr.tool_calls],
                "source_flow": tr.source_flow,
                "observations": tr.observations,
                "matches": matches,
            }

        def answer(msgs):
            with request_scope(ans_budget):
                resp = bounded_chat(ans_model, msgs, [], ans_budget)
            return {
                "reply": (resp.content or "").strip(),
                "tokens": _usage_tokens(resp.trace.token_usage) if resp.trace else 0,
                "reasoning_tokens": int(getattr(resp.trace.token_usage, "reasoning_tokens", 0) or 0)
                if resp.trace
                else 0,
            }

        t0 = time.monotonic()
        records = {}
        for _, pair, db, mode in groups:
            records.update(
                _run_group(
                    out_dir,
                    q,
                    pair,
                    [identity, mode],
                    lambda db=db, mode=mode: search_capture(db, mode),
                    answer,
                    repeat_control=repeat_control,
                    fit_budget=ans_budget,
                )
            )
        meta = {
            "id": qid,
            "ability": q["ability"],
            "seconds": round(time.monotonic() - t0, 1),
            "prefs_matched": records["B_rules"]["preferences_count"],
            "search_tokens": {k: records[pair[0]]["search_tokens"] for k, pair, _, _ in groups},
            "ans_tokens": {a[0]: records[a]["tokens"] for a in arms},
            "reused": [a for a in arms if "reused_from" in records[a]],
            "tools": dict(collections.Counter(records["A_base"]["tools"])),
        }
        write(meta_f, meta)
        print(
            f"[{suite_name}] {qid} prefs={meta['prefs_matched']} dt={meta['seconds']}s", flush=True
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
    after = _usage_snapshot(out_dir)
    summary = {
        "suite": suite_name,
        "usage": {
            "before": before,
            "cumulative": after,
            "this_invocation": {
                k: {m: n - before[k][m] for m, n in row.items()} for k, row in after.items()
            },
        },
        "identical_answers_reused": sum(len(m["reused"]) for m in metas),
        "layers": {"flat": flat_info, "struct": struct_info},
        "efficiency": {
            "n": len(metas),
            "prefs_triggered_qs": sum(1 for m in metas if m["prefs_matched"] > 0),
            "avg_search_tokens": {
                k: round(statistics.mean(m["search_tokens"][k] for m in metas), 1)
                for k, _, _, _ in groups
            },
            "avg_total_tokens": {
                a: round(
                    statistics.mean(m["search_tokens"][k] + m["ans_tokens"][a[0]] for m in metas), 1
                )
                for k, pair, _, _ in groups
                for a in pair
            },
        },
        "protocol": j_rep["protocol"],
        "diagnostic": j_rep["summary"],
    }
    write(out_dir / "summary.json", summary)
    print(
        f"=== [paired {suite_name}] ===",
        {k: v["official_score"] for k, v in j_rep["summary"].items()},
        flush=True,
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=BEAM_OUT / "beam-paired-ablation")
    parser.add_argument(
        "--reuse-layers", type=Path, help="Read verified per-suite DBs from a previous run"
    )
    parser.add_argument(
        "--repeat-control", action="store_true", help="Resample identical answer inputs"
    )
    parser.add_argument("--max-questions", type=int, help="Smoke-test a prefix of each suite")
    parser.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    parser.add_argument("--base-url", default="https://www.moyu.cn/v1")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")

    specs = [
        (
            "100K_idx17",
            DATA_DIR / "100K-00000-of-00001.parquet",
            17,
            BEAM_OUT / "beam-100k-v14-checkpoints/idx17/graph.db",
        ),
        (
            "500K_idx0",
            DATA_DIR / "500K-00000-of-00001.parquet",
            0,
            BEAM_OUT / "beam-500k-v15-idx0/graph.db",
        ),
        (
            "1M_idx0",
            DATA_DIR / "1M-00000-of-00001.parquet",
            0,
            BEAM_OUT / "beam-1m-v15-idx0/graph.db",
        ),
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
                repeat_control=args.repeat_control,
                max_questions=args.max_questions,
                existing_layers=args.reuse_layers / name / "dbs" if args.reuse_layers else None,
            ): name
            for name, pq, idx, src_db in specs
        }
        for fut in as_completed(futs):
            k = futs[fut]
            results[k] = fut.result()

    args.out.mkdir(parents=True, exist_ok=True)
    write(args.out / "summary.json", results)
    print("=== PAIRED DIAGNOSTIC COMPLETE ===", flush=True)
    for k, v in results.items():
        print(k, {a: s["official_score"] for a, s in v["diagnostic"].items()}, flush=True)


if __name__ == "__main__":
    main()
