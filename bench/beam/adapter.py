"""BEAM dialogue transcript adapter implementing ``mcs.core.adapters.SourceAdapter``.

All BEAM-specific turn wrapper syntax (``[Time Anchor: ...]``, ``[Turn N] Role:``,
``User:``/``Assistant:``, and English month-name header dates) lives strictly here
under ``bench/beam/`` instead of inside ``mcs.core``.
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

_ANCHOR_BRACKET = re.compile(
    r"\[(?:Time\s+Anchor|Date|Timestamp|日期|时间)\s*[:：]\s*([^\]]{4,40})\]",
    re.I,
)
_ANCHOR_LINE = re.compile(
    r"(?:^|\n)\s*(?:Date|Timestamp|日期|时间)\s*[:：]\s*([^\n]{4,32})",
    re.I,
)
_PLACE_BRACKET = re.compile(
    r"\[(?:Location|Place|地点|位置)\s*[:：]\s*([^\]]{1,48})\]",
    re.I,
)
_ISO_DATE = re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b")
_MDY_DATE = re.compile(
    rf"\b({_MONTH_ALT})[-\s]+(\d{{1,2}})(?:st|nd|rd|th)?,?[-\s]+(\d{{4}})\b",
    re.I,
)
_DMY_DATE = re.compile(
    rf"\b(\d{{1,2}})[-\s]+({_MONTH_ALT}),?[-\s]+(\d{{4}})\b",
    re.I,
)
_CJK_DATE = re.compile(r"(\d{4})年(\d{1,2})月(?:(\d{1,2})日)?")
_MY_DATE = re.compile(rf"\b({_MONTH_ALT})[-\s]+(\d{{4}})\b", re.I)

_TURN_LINE = re.compile(
    r"^(?:\[(?:Time\s+Anchor|Date|Timestamp|Location|Place|日期|时间|地点|位置)\s*[:：][^\]]{1,48}\]\s*)*"
    r"\[Turn\s+(\d+)\]\s*([A-Za-z\u4e00-\u9fff][\w .-]{0,24}?)\s*[:：]\s*",
    re.M | re.I,
)
_ROLE_LINE = re.compile(
    r"^(?:\[(?:Time\s+Anchor|Date|Timestamp|Location|Place|日期|时间|地点|位置)\s*[:：][^\]]{1,48}\]\s*)*"
    r"(User|Assistant|System|Human|AI|Speaker\s*\d+|用户|助手)\s*[:：]\s*",
    re.M | re.I,
)


def parse_header_date(text: str) -> str | None:
    """Parse an explicit date string from a structured header bracket/line."""
    if not text:
        return None
    if m := _ISO_DATE.search(text):
        return valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if m := _MDY_DATE.search(text):
        return valid_ymd(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
    if m := _DMY_DATE.search(text):
        return valid_ymd(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    if m := _CJK_DATE.search(text):
        day = int(m.group(3)) if m.group(3) else None
        return valid_ymd(int(m.group(1)), int(m.group(2)), day)
    if m := _MY_DATE.search(text):
        return valid_ymd(int(m.group(2)), _MONTHS[m.group(1).lower()], None)
    return None


def _header_anchor(snippet: str) -> str | None:
    head = snippet[:240]
    for pat in (_ANCHOR_BRACKET, _ANCHOR_LINE):
        if m := pat.search(head):
            parsed = parse_header_date(m.group(1))
            if parsed:
                return parsed
    return None


def _header_place(snippet: str) -> str | None:
    head = snippet[:240]
    if m := _PLACE_BRACKET.search(head):
        cleaned = " ".join(m.group(1).strip(" .,;:!?\"'()[]").split())
        return cleaned[:48] or None
    return None


class BeamDialogueAdapter:
    """Segment BEAM-style multi-turn dialogue transcripts using explicit headers only.

    Never scans utterance body prose for inline dates or locations, preventing
    future goal deadlines (e.g. ``December 31, 2026``) from corrupting session time.
    Falls back to ``GenericTextAdapter`` for non-dialogue documents.
    """

    def __init__(self) -> None:
        self._fallback = GenericTextAdapter()

    def segment(self, text: str) -> list[SourceUnit]:
        if not text or not text.strip():
            return []
        matches = list(_TURN_LINE.finditer(text))
        turn_mode = True
        if len(matches) < 2:
            role_matches = list(_ROLE_LINE.finditer(text))
            if len(role_matches) >= 2:
                matches = role_matches
                turn_mode = False
        if len(matches) < 2:
            return self._fallback.segment(text)

        units: list[SourceUnit] = []
        for i, match in enumerate(matches):
            start = match.start()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            chunk = text[start:end]
            anchor = _header_anchor(chunk)
            place = _header_place(chunk)
            if turn_mode:
                seq_id: int | None = int(match.group(1))
                role: str | None = match.group(2).strip()
            else:
                seq_id = None
                role = match.group(1).strip()
            body = chunk[match.end() - start :] or chunk
            units.append(
                SourceUnit(
                    start=start,
                    end=end,
                    role=role,
                    seq_id=seq_id,
                    anchor_time=anchor,
                    place=place,
                    preview=make_preview(body),
                )
            )
        return units
