"""Unit tests for BEAM official atomic Nugget + Kendall Tau-b scorer."""

from __future__ import annotations

import math

import pytest

from bench.beam.official_judge import kendall_tau_b, score_event_ordering, score_nuggets


def test_kendall_tau_b_exact_values():
    assert math.isclose(kendall_tau_b([0, 1, 2, 3], [1, 2, 3, 4]), 1.0)
    assert math.isclose(kendall_tau_b([0, 1, 2, 3], [4, 3, 2, 1]), -1.0)
    assert math.isclose(kendall_tau_b([0, 1, 2], [1, 3, 2]), 1 / 3)
    # All-tied predictions yield 0.0 instead of dividing by zero.
    assert kendall_tau_b([0, 1, 2], [1, 1, 1]) == 0.0


def test_score_nuggets_computes_atomic_mean():
    res = score_nuggets([1, 1, 1, 1, 0], 5)
    assert res["score"] == 0.8
    assert res["hits"] == 4 and res["total"] == 5
    with pytest.raises(ValueError, match="Expected 3 nugget"):
        score_nuggets([1, 0], 3)


def test_score_event_ordering_combines_coverage_and_order():
    # Perfect order, full coverage -> 1.0
    assert score_event_ordering([1, 2, 3], 3)["score"] == 1.0
    # Reversed order, full coverage -> 0.0
    rev = score_event_ordering([3, 2, 1], 3)
    assert rev["score"] == 0.0 and rev["tau_b"] == -1.0 and rev["recall"] == 1.0
    # Two of four matched in correct order -> 0.5 * 1.0 = 0.5
    partial = score_event_ordering([1, None, 2, None], 4)
    assert partial["score"] == 0.5 and partial["recall"] == 0.5 and partial["tau_b"] == 1.0
    # Nothing matched -> 0.0
    assert score_event_ordering([None, None], 2)["score"] == 0.0
    # Single match credits coverage directly.
    one = score_event_ordering([None, 1, None], 3)
    assert one["recall"] == round(1 / 3, 4) and one["score"] == round(1 / 3, 4)
