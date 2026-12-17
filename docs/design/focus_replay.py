"""Run from repository root with python -m docs.design.focus_replay.

Synthetic projection test only. Counts characters, not provider tokens.
"""

import json

from mcs_agent.context import SessionContext, _message_text


def replay(turns=100, budget=4096):
    old = SessionContext(budget, count_tokens=len)
    task = [
        {"role": "system", "content": "只引用证据，检查例外。"},
        {"role": "user", "content": "比较甲乙两人的工作部门与正式编制。"},
    ]
    history = task.copy()
    archive = {}
    first_over = None
    peak = 0
    for i in range(turns):
        focus = "甲" if i % 2 == 0 else "乙"
        call = {
            "id": str(i),
            "type": "function",
            "function": {
                "name": "search",
                "arguments": json.dumps({"query": focus, "page": i // 2}),
            },
        }
        assistant = {"role": "assistant", "content": "", "tool_calls": [call]}
        raw = f"[id:e{i}] {focus} 第{i // 2}页 " + "履历" * 250
        if i == 0:
            raw += "甲是借调人员，编制不在本部门。"
        archive[i] = raw
        if first_over is None:
            history.append(assistant)
            result = old.register_result(raw, call, len(history), i)
            history.append({"role": "tool", "tool_call_id": str(i), "content": result})
            view = old.assemble(history, i + 1, turns + 1)
            size = sum(len(_message_text(m)) for m in view)
            if size > budget:
                first_over = i + 1, size
        # New projection uses a completed pair, not the historical transcript.
        pair = [assistant, {"role": "tool", "tool_call_id": str(i), "content": raw}]
        overview = {"role": "user", "content": f"当前核对{focus}。例外待核查，引用 e0。"}
        current = task + [overview, *pair]
        if i == turns - 1:
            current.append({"role": "user", "content": archive[0]})
            assert "编制不在本部门" in current[-1]["content"]
        elif i > 0:
            assert all("借调人员" not in _message_text(m) for m in current)
        size = sum(len(_message_text(m)) for m in current)
        assert size <= budget
        peak = max(peak, size)
    print("v1 first over (round, chars)", first_over)
    print("bounded projection (rounds, peak chars)", turns, peak)


if __name__ == "__main__":
    replay()
