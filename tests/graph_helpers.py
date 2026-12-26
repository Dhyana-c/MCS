"""Synthetic graph data and fake provider."""

import json
from types import SimpleNamespace

from mcs_agent.llms import OpenAIAgentLLM


def counter(payload):
    return len(json.dumps(payload, ensure_ascii=False))


def provider(completion):
    llm = OpenAIAgentLLM(model="test", api_key="")

    def create(**payload):
        msg = completion(payload)
        message = SimpleNamespace(model_dump=lambda: msg)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return llm


def action(tool, **args):
    return {
        "tool_calls": [
            {
                "id": "call",
                "type": "function",
                "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)},
            }
        ]
    }


def company(n=5):
    names = {"C": "公司甲", "D": "研发部", **{str(i): f"员工{i}" for i in range(n)}}
    facts = [("D", "C", "研发部属于公司甲")]
    for i in range(n):
        facts.extend([(str(i), "C", f"员工{i}属于公司甲"), (str(i), "D", f"员工{i}属于研发部")])
    event = "员工0于2024年1月加入公司甲"
    doc = "。".join([item[2] for item in facts] + [event])
    data = {
        "entities": [{"id": k, "name": v, "quote": v} for k, v in names.items()],
        "facts": [{"text": s, "refs": [x, y], "quote": s} for x, y, s in facts],
        "events": [
            {
                "text": event,
                "refs": ["0", "C"],
                "quote": event,
                "time": "2024年1月",
                "date": "2024-01",
            }
        ],
    }
    return doc, data


def dense_rows(batch, n=80):
    return "".join(
        f"第{batch:03d}组设备{i:03d}号在{(7 * i + batch) % 24:02d}时登记，读数{(i * 37 + batch) % 991}，巡检员{i % 9}确认。"
        for i in range(n)
    )


def seed(graph, dense=False):
    """Three archive records whose decisive fact sits far beyond the search preview."""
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
