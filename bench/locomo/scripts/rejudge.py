"""离线 judge 多数票：对 qa_results 每题 judge N 次取多数，消除 ±5pt 方差。

conv-26 单次 judge ±5pt 噪声淹没小修复（memory: judge 重跑方差是元凶）；多次取多数
看清真实基线 + 输出摇摆题清单（票数非一致的题 = judge 不确定的边界 case）。

不改 ``metrics.judge_correct``（离线复用）；输出 ``qa_results_*_rejudged.jsonl``：
每条加 ``judge_votes``（N 次票）、``judge_correct_single``（原单次）、``judge_correct``
覆盖为多数票。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bench.locomo.metrics import judge_correct  # noqa: E402
from bench.locomo.scripts.agent_eval import _make_llm_call  # noqa: E402

NAMES = {1: "multihop", 2: "temporal", 3: "open", 4: "singlehop", 5: "adv"}


def rejudge(in_path: Path, out_path: Path, llm, n: int = 3, workers: int = 6) -> tuple[float, list]:
    """对 in_path 每题 judge n 次取多数，写 out_path，返回 (overall, 摇摆题)。"""
    recs = [json.loads(line) for line in open(in_path, encoding="utf-8") if line.strip()]

    def judge_one(r):
        votes = []
        for _ in range(n):
            try:
                c = judge_correct(
                    r["question"], r["reply"], r["category"],
                    gold_answer=r.get("gold_answer"),
                    adversarial_answer=r.get("adversarial_answer"),
                    llm_call=llm,
                )
                votes.append(bool(c))
            except Exception:
                votes.append(None)
        return r, votes

    results = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(judge_one, r): r for r in recs}
        done = 0
        for fut in as_completed(futs):
            r, votes = fut.result()
            r2 = dict(r)
            r2["judge_votes"] = votes
            r2["judge_correct_single"] = r.get("judge_correct")
            # 多数票仅在有效票中计算；全失败或平票记 None（不计入错题或分母）。
            valid = [v for v in votes if v is not None]
            yes = sum(1 for v in valid if v)
            no = len(valid) - yes
            if not valid or yes == no:
                r2["judge_correct"] = None
            else:
                r2["judge_correct"] = yes > no
            results.append(r2)
            done += 1
            if done % 30 == 0:
                print(f"  {done}/{len(recs)}", flush=True)

    results.sort(key=lambda r: r["qid"])
    out_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in results) + "\n",
        encoding="utf-8",
    )

    by = defaultdict(lambda: [0, 0])
    swings = []
    unjudged = 0
    for r in results:
        if r["judge_correct"] is None:
            unjudged += 1
            swings.append((r["qid"][:8], r["category"], r["judge_votes"], None))
            continue
        by[r["category"]][1] += 1
        if r["judge_correct"]:
            by[r["category"]][0] += 1
        if len({v for v in r["judge_votes"] if v is not None}) > 1:  # 有效票非全一致 = 摇摆题
            swings.append((r["qid"][:8], r["category"], r["judge_votes"], r["judge_correct"]))

    tot = sum(v[0] for v in by.values())
    denom = sum(v[1] for v in by.values())
    single_tot = sum(1 for r in results if r.get("judge_correct_single"))
    pct = (tot / denom * 100) if denom else 0.0
    print(f"\n=== {in_path.parent.name} rejudged (n={n}) ===")
    print(f"overall 多数票 {tot}/{denom} = {pct:.1f}% (未决/全失败 {unjudged})"
          f"  | 原单次 {single_tot}/{len(results)} = {single_tot/len(results)*100:.1f}%")
    for c in sorted(by):
        cor, t = by[c]
        print(f"  cat{c} {NAMES[c]:10s}: {cor}/{t} = {cor/t*100:.1f}%")
    print(f"摇摆题（{n}票非一致或未决）: {len(swings)}/{len(results)}")
    return (tot / denom if denom else 0.0), swings


def main() -> None:
    ap = argparse.ArgumentParser(prog="bench.locomo.scripts.rejudge")
    ap.add_argument("--n", type=int, default=3, help="每题 judge 次数（奇数取多数）")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("versions", nargs="*", default=["v13_v4pro", "v12_v4flash"])
    args = ap.parse_args()

    llm = _make_llm_call()
    base = Path("bench/locomo/outputs/agent_run")
    summary = {}
    for v in args.versions:
        inp = base / v / "qa_results_conv-26.jsonl"
        if not inp.exists():
            print(f"跳过 {v}: {inp} 不存在")
            continue
        outp = base / v / "qa_results_conv-26_rejudged.jsonl"
        overall, swings = rejudge(inp, outp, llm, n=args.n, workers=args.workers)
        summary[v] = (overall, len(swings))
    print("\n=== 汇总 ===")
    for v, (ov, ns) in summary.items():
        print(f"  {v}: overall {ov*100:.1f}%, 摇摆题 {ns}")


if __name__ == "__main__":
    main()
