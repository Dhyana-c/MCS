from types import SimpleNamespace

from bench.multihop_rag.controlled import sample
from bench.multihop_rag.controlled_report import event_check
from mcs import Graph


def test_controlled_sample_is_paired_and_balanced():
    qs = [
        SimpleNamespace(query_id=str(i), question_type=t)
        for i, t in enumerate(["a", "b", "null_query"] * 10)
    ]
    keys = [q.query_id for q in qs]
    picked = sample(qs, keys, 42, 4)
    assert picked == sample(qs, keys, 42, 4)
    assert [q.question_type for q in picked] == ["a", "b"] * 4
    assert len({q.query_id for q in picked}) == 8


def test_calendar_pagination_covers_beyond_first_page():
    graph = Graph(":memory:")
    try:
        events = []
        for i in range(1, 23):
            date = f"2025-01-{i:02d}"
            text = f"on {date} station logged record {i}"
            events.append(dict(text=text, quote=text, refs=["s"], time=date, date=date))
        graph.ingest(
            ". ".join(e["text"] for e in events),
            data=dict(
                entities=[dict(id="s", name="station", quote="station")], facts=[], events=events
            ),
        )
        stats = event_check(graph)
        assert stats["entities"] == 1
        assert stats["max_events"] == 22
        assert stats["first_page"] == 20 / 22
        assert stats["all_pages"] == 1
        assert stats["sample5"] == 5 / 22
    finally:
        graph.shutdown()
