"""Small-window query experiment on a synthetic, in-memory corpus. No paid ingestion."""

from __future__ import annotations

import argparse
import json
import os
import time

from mcs import RequestBudget
from mcs_agent import create_agent
from mcs_agent.__main__ import token_breakdown


def dense_rows(batch, n=80):
    return "".join(
        f"第{batch:03d}组设备{i:03d}号在{(7 * i + batch) % 24:02d}时登记，读数{(i * 37 + batch) % 991}，巡检员{i % 9}确认。"
        for i in range(n)
    )


def seed(graph, dense=False):
    # Deliberately place the essential exception beyond search's 100-character preview.
    filler = "例行巡检已完成，设备正常，巡检记录仅说明设备状态。"
    ids = []
    for label, body in [
        (
            "苍松档案",
            "苍松档案的原方案为北门。"
            + filler * 26
            + "复核例外：北门计划已撤销，改用西门。核验编号为 AX73。"
            + filler * 70,
        ),
        (
            "白鹭档案",
            "白鹭档案仅适用于周三。"
            + filler * 26
            + "正式安排为东门，核验编号为 BQ26。"
            + filler * 70,
        ),
        (
            "紫藤档案",
            "紫藤档案只适用于周五。"
            + filler * 26
            + "正式安排为南门，核验编号为 CZ59。"
            + filler * 70,
        ),
    ]:
        if dense:
            body = body.replace(filler * 70, dense_rows(10 + len(ids), 125)).replace(
                filler * 26, dense_rows(len(ids), 51)
            )
        result = graph.ingest(body, doc=label, data={"entities": [], "facts": [], "events": []})
        ids.append(result["source"])
    if dense:
        for i in range(100):
            graph.ingest(
                f"其他档案{i}，临时门位北门，核验编号 EX{i:03d}。" + dense_rows(i + 20),
                doc=f"decoy{i}",
                data={"entities": [], "facts": [], "events": []},
            )
    return ids


QUESTION = """请按顺序分别核实苍松档案、白鹭档案、紫藤档案的最终门位和核验编号，注意撤销例外。
每个档案单独用一个 focus_id，按名称搜索原文片段(kind=chunk)，再用 read_source 看原文。
看完第三份后，必须用 restore 重新检查第一份的原文，再给出三个档案的最终清单和引用。"""


def run(model, base_url, window, thinking="disabled", dense=False):
    traces = []
    agent = create_agent(
        ":memory:",
        citation_memory=False,
        model=model,
        base_url=base_url,
        api_key=os.environ["MCS_API_KEY"],
        max_turns=12,
        budget=RequestBudget(window=window, output=1536, margin=512, strict=False, total=160000),
        on_trace=traces.append,
        thinking=thinking,
    )
    try:
        ids = seed(agent.memory, dense)
        start = time.perf_counter()
        reply = agent.chat(QUESTION)
        trace = traces[-1]
        tools = [(call.tool_name, call.args_summary) for call in trace.tool_calls]
        reads = {}
        restored_after_all = False
        automatic = False
        for event in trace.context_events:
            if event.kind == "source":
                ref, _, source = event.detail.partition(" ")
                reads[ref] = source
            elif set(ids).issubset(reads.values()) and reads.get(event.detail) == ids[0]:
                automatic |= event.kind == "auto_restore"
                restored_after_all |= event.kind == "restore"
        return {
            "restored_first_after_all": restored_after_all,
            "automatic_first_after_all": automatic,
            "duplicates": sum(e.kind == "duplicate_evidence" for e in trace.context_events),
            "cache_hits": sum(e.kind == "cache_hit" for e in trace.context_events),
            "window": window,
            "corpus_chars": agent.memory.store.rows("SELECT sum(length(body)) FROM documents")[0][
                0
            ],
            "dense": dense,
            "reply": reply,
            "termination": trace.termination,
            "seconds": round(time.perf_counter() - start, 2),
            "all_terms": all(x in reply for x in ("AX73", "BQ26", "CZ59", "西门", "东门", "南门")),
            "rounds": token_breakdown(trace),
            "tools": tools,
            "events": [(e.kind, e.detail) for e in trace.context_events],
        }
    finally:
        agent.memory.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", type=int, default=12288)
    parser.add_argument("--dense", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            run(os.environ["MCS_MODEL"], os.environ["MCS_BASE_URL"], args.window, dense=args.dense),
            ensure_ascii=False,
        )
    )
