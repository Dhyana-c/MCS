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
