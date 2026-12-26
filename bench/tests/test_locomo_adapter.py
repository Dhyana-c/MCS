"""Tests for LoCoMo dialogue adapter isolated outside ``mcs.core``."""

from __future__ import annotations

from bench.locomo.adapter import LoCoMoDialogueAdapter


def test_locomo_adapter_parses_timestamped_speaker_headers_only():
    text = (
        "[4:04 pm on 20 January, 2023] Speaker P2 (Gina): Hey Jon! My deadline is December 31, 2026.\n"
        "[4:04 pm on 20 January, 2023] Speaker P1 (Jon): Lost my job yesterday; back in 2019 I taught.\n"
        "[9:15 am on 3 February, 2023] Speaker P2 (Gina): Opened the shop today!\n"
    )
    units = LoCoMoDialogueAdapter().segment(text)
    assert len(units) == 3
    assert (units[0].role, units[0].anchor_time) == ("Gina", "2023-01-20")
    assert (units[1].role, units[1].anchor_time) == ("Jon", "2023-01-20")
    assert (units[2].role, units[2].anchor_time) == ("Gina", "2023-02-03")
    assert "December 31, 2026" in units[0].preview


def test_locomo_adapter_falls_back_to_generic_prose():
    prose = "# Summary\nPlain text without LoCoMo speaker lines.\n\nSecond paragraph."
    units = LoCoMoDialogueAdapter().segment(prose)
    assert len(units) >= 1
    assert all(u.role is None and u.anchor_time is None for u in units)
