"""LoCoMo dialogue transcript adapter implementing ``mcs.core.adapters.SourceAdapter``.

Parses LoCoMo turn lines of the form:
``[4:04 pm on 20 January, 2023] Speaker P2 (Gina): ...``
Strictly extracts date/speaker from the leading bracketed header only — never
scans utterance body prose for inline dates or locations.
"""

from __future__ import annotations

import re

from mcs.core.adapters import GenericTextAdapter, SourceUnit, make_preview, valid_ymd

_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))

_LOCOMO_LINE = re.compile(
    rf"^\[[^\]]*?(\d{{1,2}})\s+({_MONTH_ALT}),?\s+(\d{{4}})\]\s*"
    r"Speaker\s+(P\d+)\s*\(([^)\n]{1,48})\)\s*:\s*",
    re.M | re.I,
)
_LOCOMO_SIMPLE_LINE = re.compile(
    r"^\[[^\]]*\]\s*Speaker\s+(P\d+)\s*\(([^)\n]{1,48})\)\s*:\s*",
    re.M | re.I,
)


class LoCoMoDialogueAdapter:
    """Segment LoCoMo timestamped dialogue lines using structured headers only."""

    def __init__(self) -> None:
        self._fallback = GenericTextAdapter()

    def segment(self, text: str) -> list[SourceUnit]:
        if not text or not text.strip():
            return []
        matches = list(_LOCOMO_LINE.finditer(text))
        dated = True
        if not matches:
            matches = list(_LOCOMO_SIMPLE_LINE.finditer(text))
            dated = False
        if not matches:
            return self._fallback.segment(text)

        units: list[SourceUnit] = []
        for i, match in enumerate(matches):
            start = match.start()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            if dated:
                day = int(match.group(1))
                month = _MONTHS[match.group(2).lower()]
                year = int(match.group(3))
                anchor = valid_ymd(year, month, day)
                role = match.group(5).strip()
            else:
                anchor = None
                role = match.group(2).strip()
            body = text[match.end() : end]
            units.append(
                SourceUnit(
                    start=start,
                    end=end,
                    role=role,
                    anchor_time=anchor,
                    preview=make_preview(body),
                )
            )
        return units
