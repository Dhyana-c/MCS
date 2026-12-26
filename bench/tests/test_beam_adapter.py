"""Tests for BEAM-specific dialogue adapter isolated outside ``mcs.core``."""

from __future__ import annotations

from bench.beam.adapter import BeamDialogueAdapter, parse_header_date


def test_beam_adapter_parses_turns_roles_and_explicit_headers_only():
    text = (
        "[Time Anchor: March-03-2024] [Location: Seattle] [Turn 0] User: Starting project planning.\n"
        "[Turn 1] Assistant: What is your target deadline?\n"
        "[Turn 2] User: Target amount $5,000, end date December 31, 2026. "
        "Remember back in 2023-06-15 when I was in Tokyo for Flask.\n"
        "[Time Anchor: April-10-2024] [Turn 3] User: Checking in again.\n"
    )
    units = BeamDialogueAdapter().segment(text)
    assert len(units) == 4
    assert (units[0].seq_id, units[0].role, units[0].anchor_time, units[0].place) == (
        0,
        "User",
        "2024-03-03",
        "Seattle",
    )
    assert (units[1].seq_id, units[1].role, units[1].anchor_time) == (1, "Assistant", None)
    # Body dates (2026-12-31, 2023-06-15) and body places (Tokyo, Flask) must NOT become anchors.
    assert (units[2].seq_id, units[2].anchor_time, units[2].place) == (2, None, None)
    assert (units[3].seq_id, units[3].anchor_time) == (3, "2024-04-10")


def test_beam_header_date_rejects_invalid_calendar_dates():
    assert parse_header_date("March-03-2024") == "2024-03-03"
    assert parse_header_date("2024年4月10日") == "2024-04-10"
    assert parse_header_date("2024-02-31") is None
    assert parse_header_date("2024-04-31") is None


def test_beam_adapter_falls_back_to_generic_prose():
    prose = "# Notes\nA short plain paragraph without dialogue turn wrappers.\n\nSecond paragraph."
    units = BeamDialogueAdapter().segment(prose)
    assert len(units) >= 1
    assert all(u.role is None and u.seq_id is None for u in units)
