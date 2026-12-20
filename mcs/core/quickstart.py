"""Shared five-minute quickstart story used by offline demo, Python examples, and Web UI."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QuickstartStory:
    lang: str
    documents: tuple[tuple[str, str], ...]
    extractions: dict[str, dict]
    question: str
    unanswerable_question: str
    expected_answer_terms: tuple[str, ...]
    mock_answer: str
    mock_unanswerable: str


_ZH_STORY = QuickstartStory(
    lang="zh",
    documents=(
        ("hr_record_zh.txt", "张三于 2022 年加入星海科技，正式编制属于研发部。"),
        ("project_record_zh.txt", "研发部下设智能平台组，负责人是李四。"),
        ("recent_notice_zh.txt", "2025 年 3 月，张三被临时借调至市场部，借调期间保留原编制。"),
    ),
    extractions={
        "hr_record_zh.txt": {
            "entities": [
                {"id": "zhang", "name": "张三", "quote": "张三"},
                {"id": "xh", "name": "星海科技", "quote": "星海科技"},
                {"id": "rd", "name": "研发部", "quote": "研发部"},
            ],
            "facts": [
                {
                    "text": "张三的正式编制属于研发部",
                    "quote": "正式编制属于研发部",
                    "refs": ["zhang", "rd"],
                }
            ],
            "events": [
                {
                    "text": "张三于 2022 年加入星海科技",
                    "quote": "张三于 2022 年加入星海科技",
                    "refs": ["zhang", "xh"],
                    "time": "2022 年",
                    "date": "2022",
                }
            ],
        },
        "project_record_zh.txt": {
            "entities": [
                {"id": "rd", "name": "研发部", "quote": "研发部"},
                {"id": "ipg", "name": "智能平台组", "quote": "智能平台组"},
                {"id": "li", "name": "李四", "quote": "李四"},
            ],
            "facts": [
                {
                    "text": "研发部下设智能平台组",
                    "quote": "研发部下设智能平台组",
                    "refs": ["rd", "ipg"],
                },
                {
                    "text": "智能平台组的负责人是李四",
                    "quote": "智能平台组，负责人是李四",
                    "refs": ["ipg", "li"],
                },
            ],
            "events": [],
        },
        "recent_notice_zh.txt": {
            "entities": [
                {"id": "zhang", "name": "张三", "quote": "张三"},
                {"id": "mkt", "name": "市场部", "quote": "市场部"},
            ],
            "facts": [
                {
                    "text": "张三借调期间保留原编制",
                    "quote": "借调期间保留原编制",
                    "refs": ["zhang", "mkt"],
                }
            ],
            "events": [
                {
                    "text": "2025 年 3 月，张三被临时借调至市场部",
                    "quote": "2025 年 3 月，张三被临时借调至市场部",
                    "refs": ["zhang", "mkt"],
                    "time": "2025 年 3 月",
                    "date": "2025-03",
                }
            ],
        },
    },
    question="2025 年 3 月，张三被借调到哪个部门？借调期间他的正式编制属于哪里？研发部下属智能平台组的负责人是谁？",
    unanswerable_question="李四是什么时候加入星海科技的？他的薪资是多少？",
    expected_answer_terms=("市场部", "研发部", "李四"),
    mock_answer=(
        "张三于 2025 年 3 月被临时借调至市场部工作 [recent_notice_zh.txt]，"
        "但借调期间保留原编制，正式编制仍属于研发部 [hr_record_zh.txt]。"
        "研发部下设的智能平台组负责人是李四 [project_record_zh.txt]。"
    ),
    mock_unanswerable="当前记忆库中没有李四入职日期和薪资的原文依据，无法回答。",
)

_EN_STORY = QuickstartStory(
    lang="en",
    documents=(
        (
            "hr_record_en.txt",
            "Alice joined Starlight Tech in 2022, and her official headcount belongs to the R&D Department.",
        ),
        (
            "project_record_en.txt",
            "The R&D Department oversees the Platform Group, which is led by Bob.",
        ),
        (
            "recent_notice_en.txt",
            "In March 2025, Alice was temporarily seconded to the Marketing Department while keeping her original headcount.",
        ),
    ),
    extractions={
        "hr_record_en.txt": {
            "entities": [
                {"id": "alice", "name": "Alice", "quote": "Alice"},
                {"id": "starlight", "name": "Starlight Tech", "quote": "Starlight Tech"},
                {"id": "rd", "name": "R&D Department", "quote": "R&D Department"},
            ],
            "facts": [
                {
                    "text": "Alice's official headcount belongs to the R&D Department",
                    "quote": "her official headcount belongs to the R&D Department",
                    "refs": ["alice", "rd"],
                }
            ],
            "events": [
                {
                    "text": "Alice joined Starlight Tech in 2022",
                    "quote": "Alice joined Starlight Tech in 2022",
                    "refs": ["alice", "starlight"],
                    "time": "2022",
                    "date": "2022",
                }
            ],
        },
        "project_record_en.txt": {
            "entities": [
                {"id": "rd", "name": "R&D Department", "quote": "R&D Department"},
                {"id": "platform", "name": "Platform Group", "quote": "Platform Group"},
                {"id": "bob", "name": "Bob", "quote": "Bob"},
            ],
            "facts": [
                {
                    "text": "The R&D Department oversees the Platform Group",
                    "quote": "The R&D Department oversees the Platform Group",
                    "refs": ["rd", "platform"],
                },
                {
                    "text": "The Platform Group is led by Bob",
                    "quote": "Platform Group, which is led by Bob",
                    "refs": ["platform", "bob"],
                },
            ],
            "events": [],
        },
        "recent_notice_en.txt": {
            "entities": [
                {"id": "alice", "name": "Alice", "quote": "Alice"},
                {"id": "mkt", "name": "Marketing Department", "quote": "Marketing Department"},
            ],
            "facts": [
                {
                    "text": "Alice keeps her original headcount during secondment",
                    "quote": "while keeping her original headcount",
                    "refs": ["alice", "mkt"],
                }
            ],
            "events": [
                {
                    "text": "In March 2025, Alice was temporarily seconded to the Marketing Department",
                    "quote": "In March 2025, Alice was temporarily seconded to the Marketing Department",
                    "refs": ["alice", "mkt"],
                    "time": "March 2025",
                    "date": "2025-03",
                }
            ],
        },
    },
    question=(
        "In March 2025, which department was Alice seconded to, which department retained her official headcount, "
        "and who leads the Platform Group under R&D?"
    ),
    unanswerable_question="When did Bob join Starlight Tech, and what is his salary?",
    expected_answer_terms=("Marketing", "R&D", "Bob"),
    mock_answer=(
        "Alice was temporarily seconded to the Marketing Department in March 2025 [recent_notice_en.txt], "
        "while keeping her official headcount in the R&D Department [hr_record_en.txt]. "
        "The Platform Group under the R&D Department is led by Bob [project_record_en.txt]."
    ),
    mock_unanswerable=(
        "The memory store contains no source evidence for Bob's join date or salary, "
        "so this cannot be answered."
    ),
)

_STORIES = {"zh": _ZH_STORY, "en": _EN_STORY}


def get_quickstart_story(lang: str = "en") -> QuickstartStory:
    if lang not in _STORIES:
        raise ValueError(f"Unsupported quickstart language: {lang!r} (expected 'en' or 'zh')")
    return _STORIES[lang]


def load_quickstart_demo(graph, lang: str = "en") -> dict:
    """Ingest the shared three-document story deterministically with zero LLM calls."""
    story = get_quickstart_story(lang)
    results = []
    # IDs in this offline fixture are shared across its three documents.
    # Bind those IDs only within this story; live ingestion still resolves via the model.
    known = {}
    for doc_name, text in story.documents:
        data = story.extractions[doc_name]
        result = graph.ingest(text, doc=doc_name, chunk="0", data=data, bindings=known)
        if result.get("duplicate"):
            # Allow a partially loaded fixture to resume without merging by global name.
            names = {item["name"]: item["id"] for item in data["entities"]}
            for key, name in graph.store.rows(
                """SELECT n.id,n.name FROM evidence e JOIN nodes n ON n.id=e.obj
                WHERE e.source=? AND n.kind='entity'""",
                result["source"],
            ):
                if name in names:
                    known[names[name]] = key
        else:
            known.update(result["entities"])
        results.append(result)
    return {
        "lang": lang,
        "documents": len(story.documents),
        "results": results,
        "summary": graph.graph_summary(),
        "question": story.question,
        "unanswerable_question": story.unanswerable_question,
    }
