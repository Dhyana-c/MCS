"""A read can return several spans. Its unit of cost is still one tool call."""

from bench.read_coverage import audit_reads


def observation(turn, *spans):
    return {
        "tool": "read_source",
        "turn": turn,
        "spans": [
            {"source": sid, "start": a, "end": b, "coordinates": coordinates}
            for sid, a, b, coordinates in spans
        ],
    }


def test_different_coordinates_and_multiple_spans_count_as_one_call():
    locations = {"a": ("doc-v1", 0), "b": ("doc-v1", 10), "c": ("doc-v2", 0)}
    first = ("a", 0, 10, "chunk")
    second = ("b", 0, 10, "chunk")
    obs = {
        "R1": observation(1, first),
        "R2": observation(1, first, second),
        "R3": observation(1, second),
        "R4": observation(2, ("a", 4, 16, "document")),
        "R5": observation(2, ("c", 0, 10, "chunk")),
        "R6": observation(3, first),
        "R7": observation(3, first),
        "R8": observation(3),
        "R9": {"tool": "restore", "turn": 3, "spans": []},
    }
    counts = audit_reads(obs, locations)
    assert counts["reads"] == 7
    assert counts["spans"] == 8
    assert counts["new"] == 3
    assert counts["same_turn"] == 1
    assert counts["earlier_turn"] == 3
    assert counts["duplicate_only_read_turns"] == 1
    assert counts["read_turns"] == 3


def test_legacy_trace_does_not_invent_turn_numbers():
    item = observation(None, ("a", 0, 10, "chunk"))
    counts = audit_reads({"R1": item, "R2": item}, {})
    assert counts["unknown_turn"] == 1
    assert counts["same_turn"] == counts["earlier_turn"] == 0
    assert counts["read_turns"] == 0


def test_mixed_trace_does_not_assign_missing_turn_to_current_turn():
    span = ("a", 0, 10, "chunk")
    counts = audit_reads(
        {"R1": observation(None, span), "R2": observation(2, span), "R3": observation(3, span)},
        {},
    )
    assert counts["unknown_turn"] == 1
    assert counts["earlier_turn"] == 1
    assert counts["same_turn"] == 0
