"""Follow one source through the real graph without a model, service or disk DB.

Run from the repository root with python -m examples.inspect_memory.
The supplied extraction is a fixture. A normal document import uses the LLM.
"""

from mcs import Graph


def main():
    job = "周岚在航运部任职。"
    org = "航运部隶属云港公司。"
    preference = "周岚偏好书面通知。"
    missing = "本周暂停发货。"
    event = "2025-06-12 周岚到航运部报到。"
    body = "\n".join([job, org, preference, missing, event])
    extraction = {
        "entities": [
            {"id": "p", "name": "周岚", "quote": job},
            {"id": "d", "name": "航运部", "quote": org},
            {"id": "c", "name": "云港公司", "quote": org},
        ],
        "facts": [
            {"text": job, "quote": job, "refs": ["p", "d"]},
            {"text": org, "quote": org, "refs": ["d", "c"]},
            {"text": preference, "quote": preference, "refs": ["p"]},
            {"text": missing, "quote": missing, "refs": []},
        ],
        "events": [
            {
                "text": event,
                "quote": event,
                "refs": ["p", "d"],
                "time": "2025-06-12",
                "date": "2025-06-12",
            }
        ],
    }
    graph = Graph(":memory:")
    try:
        result = graph.ingest(body, doc="notice", data=extraction)
        ids = result["entities"]
        print(
            f"实体 {len(ids)}，事实 {len(result['facts'])}，"
            f"事件 {len(result['events'])}，待补 {result['pending']}"
        )
        print("人员一跳", graph.associate(ids["p"]), sep="\n")
        print("从人员到公司的路径", graph.find_path(ids["p"], ids["c"]), sep="\n")
        print("按时间查报到", graph.timeline(refs=[ids["p"]]), sep="\n")
        print("回读任职原文", graph.read_source(result["facts"][0], scope="quote"), sep="\n")
        graph.build_catalog()
        print("目录预览", graph.recall(view="catalog"), sep="\n")
        again = graph.ingest(body, doc="notice", data=extraction)
        print("重复写入跳过", again["duplicate"] and again["source"] == result["source"])
    finally:
        graph.shutdown()


if __name__ == "__main__":
    main()
