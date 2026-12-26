"""Pluggable source segmentation adapters and shared document reconstruction helpers.

Keeps ``mcs.core`` free of dataset-specific dialogue wrappers or semantic NL
guessing regexes. Callers ingesting domain-structured corpora (chat logs,
transcripts, emails, books) supply a ``SourceAdapter`` that emits explicit
``SourceUnit`` boundaries and structured metadata. The default
``GenericTextAdapter`` performs pure structural Markdown/paragraph splitting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Protocol

__all__ = [
    "GenericTextAdapter",
    "SourceAdapter",
    "SourceUnit",
    "make_preview",
    "natural_key",
    "parse_iso_date",
    "reconstruct_document",
    "valid_ymd",
]

_HEADING_SPLIT = re.compile(r"(?m)(?=^#{1,4}\s+\S)")
_PARA_SPLIT = re.compile(r"\n\s*\n+")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})(?:-(\d{2}))?\b")
_WS = re.compile(r"\s+")


@dataclass(frozen=True)
class SourceUnit:
    """One unbroken structural unit in a document's character coordinate space."""

    start: int
    end: int
    role: str | None = None
    seq_id: int | None = None
    label: str | None = None
    anchor_time: str | None = None
    place: str | None = None
    depth: int = 0
    departed: bool = False
    preview: str = ""


class SourceAdapter(Protocol):
    """Protocol for splitting a full document string into ordered ``SourceUnit``s."""

    def segment(self, text: str) -> list[SourceUnit]: ...


def make_preview(text: str, limit: int = 240) -> str:
    """Collapse whitespace and truncate to a bounded single-line preview."""
    compact = _WS.sub(" ", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def valid_ymd(year: int, month: int, day: int | None) -> str | None:
    """Validate and format a Gregorian calendar date prefix (``YYYY-MM[-DD]``)."""
    if not (1900 <= year <= 2100 and 1 <= month <= 12):
        return None
    if day is None:
        return f"{year:04d}-{month:02d}"
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def parse_iso_date(text: str) -> str | None:
    """Extract and validate a strict ISO ``YYYY-MM[-DD]`` date token if present."""
    if not text:
        return None
    match = _ISO_DATE.search(text)
    if not match:
        return None
    day = int(match.group(3)) if match.group(3) else None
    return valid_ymd(int(match.group(1)), int(match.group(2)), day)


def _heading_label(block: str) -> str | None:
    first_line = block.lstrip().splitlines()[0] if block.strip() else ""
    if first_line.startswith("#"):
        stripped = first_line.lstrip("#").strip()
        return stripped[:80] or None
    return None


class GenericTextAdapter:
    """Pure structural adapter: splits Markdown headings and blank-line paragraphs."""

    def __init__(
        self,
        *,
        min_chars: int = 80,
        merge_max_chars: int = 1600,
        split_max_chars: int = 2000,
    ) -> None:
        self.min_chars = max(0, int(min_chars))
        self.merge_max_chars = max(self.min_chars, int(merge_max_chars))
        self.split_max_chars = max(200, int(split_max_chars))

    def segment(self, text: str) -> list[SourceUnit]:
        if not text or not text.strip():
            return []
        spans: list[tuple[int, int, str | None]] = []
        pos = 0
        blocks = _HEADING_SPLIT.split(text) if "\n#" in text or text.startswith("#") else [text]
        for block in blocks:
            if not block:
                continue
            b_start = pos
            pos += len(block)
            label = _heading_label(block)
            sub_start = 0
            for sep in _PARA_SPLIT.finditer(block):
                seg_end = sep.start()
                if block[sub_start:seg_end].strip():
                    spans.append((b_start + sub_start, b_start + seg_end, label))
                sub_start = sep.end()
            if block[sub_start:].strip():
                spans.append((b_start + sub_start, pos, label))
        if not spans:
            spans = [(0, len(text), None)]

        merged: list[tuple[int, int, str | None]] = []
        for s, e, label in spans:
            if (
                merged
                and (e - s) < self.min_chars
                and (e - merged[-1][0]) <= self.merge_max_chars
                and merged[-1][2] == label
            ):
                merged[-1] = (merged[-1][0], e, label)
            else:
                merged.append((s, e, label))

        units: list[SourceUnit] = []
        low = max(1, min(self.split_max_chars // 2, self.split_max_chars - 200))
        for s, e, label in merged:
            cur = s
            while e - cur > self.split_max_chars:
                upper = cur + self.split_max_chars
                cut = text.rfind("\n", cur + low, upper)
                if cut < 0:
                    cut = max(
                        text.rfind(". ", cur + low, upper),
                        text.rfind("。", cur + low, upper),
                    )
                    cut = cut + 1 if cut >= 0 else upper
                units.append(
                    SourceUnit(
                        start=cur,
                        end=cut,
                        label=label,
                        preview=make_preview(text[cur:cut]),
                    )
                )
                cur = cut
            if e > cur and text[cur:e].strip():
                units.append(
                    SourceUnit(
                        start=cur,
                        end=e,
                        label=label,
                        preview=make_preview(text[cur:e]),
                    )
                )
        return units


def natural_key(name: str) -> tuple:
    """Sort key ordering embedded numbers numerically (``part-2`` before ``part-10``)."""
    parts = re.split(r"(\d+)", str(name).lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def reconstruct_document(
    store,
    universe: str,
    doc: str,
) -> tuple[str | None, str, str, list[tuple[str, int, int]]]:
    """Return ``(original_id, title, full_text, [(source_id, start, end), ...])``."""
    orig = store.rows(
        "SELECT id, name, body FROM originals WHERE universe=? AND doc=?",
        universe,
        doc,
    )
    chunks = store.rows(
        """SELECT d.id, d.chunk, d.body, l.pos
           FROM documents d
           LEFT JOIN source_locations l ON l.source=d.id
           WHERE d.universe=? AND d.doc=?""",
        universe,
        doc,
    )
    original_id = orig[0][0] if orig else None
    title = (orig[0][1] or doc) if orig else doc
    if orig and chunks and all(r[3] is not None for r in chunks):
        _oid, _name, body = orig[0]
        chunks.sort(key=lambda r: (int(r[3]), r[0]))
        spans = [(sid, int(pos), int(pos) + len(cbody)) for sid, _chunk, cbody, pos in chunks]
        return original_id, title, body, spans
    chunks.sort(key=lambda r: (natural_key(r[1]), r[0]))
    parts: list[str] = []
    spans = []
    cursor = 0
    for sid, _chunk, cbody, _pos in chunks:
        start = cursor
        parts.append(cbody)
        cursor += len(cbody)
        spans.append((sid, start, cursor))
    return original_id, title, "".join(parts), spans
