"""Multi-axis source context frames (time + expirable place) with stack semantics.

Keeps ``documents`` text and the entity-fact bipartite graph untouched: frames
are derived source-layer coordinates ordered along each document's position
axis. Time advances monotonically (``exact`` / ``after`` / ``unknown``) while
place expires to ``unknown`` on document boundaries, date jumps, departures,
or TTL exhaustion. Nested flashbacks push a frame onto the stack and pop back
to the enclosing mainline frame when the aside ends.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

DEFAULT_PLACE_TTL = 2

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
    r"\[(?:Time\s+Anchor|Date|Timestamp|日期|时间)\s*[:：]\s*([^\]]{4,40})\]", re.I
)
_ANCHOR_LINE = re.compile(
    r"(?:^|\n)\s*(?:Date|Timestamp|日期|时间)\s*[:：]\s*([^\n]{4,32})", re.I
)
_ISO_DATE = re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b")
_MDY_DATE = re.compile(
    rf"\b({_MONTH_ALT})[-\s]+(\d{{1,2}})(?:st|nd|rd|th)?,?[-\s]+(\d{{4}})\b", re.I
)
_DMY_DATE = re.compile(rf"\b(\d{{1,2}})[-\s]+({_MONTH_ALT}),?[-\s]+(\d{{4}})\b", re.I)
_CJK_DATE = re.compile(r"(\d{4})年(\d{1,2})月(?:(\d{1,2})日)?")
_MY_DATE = re.compile(rf"\b({_MONTH_ALT})[-\s]+(\d{{4}})\b", re.I)

_PAST_CUE = re.compile(
    r"\b(?:remember(?:\s+when)?|back\s+in|flashback|years?\s+ago|used\s+to|previously|"
    r"earlier\s+in|recalling|when\s+i\s+was)\b|回忆|当年|曾经|以前|回到|前年",
    re.I,
)
_FUTURE_OR_RANGE_CUE = re.compile(
    r"\b(?:deadline|due(?:\s+date)?|end\s+date|target\s+date|goal|sav(?:e|ing|ings)|"
    r"expir(?:e|es|ed|ing)|scheduled\s+for|target(?:ed)?\s+for|planned\s+for|"
    r"interview\s+on|meeting\s+on|starting|until|by|before|after|since|from|by\s+the\s+end\s+of)\b|"
    r"截止|目标|到期|计划|预计|将于|推迟到|安排在",
    re.I,
)
_CURRENT_DATE_CUE = re.compile(
    r"\b(?:today\s+is|it's|it\s+is|date\s+is|current\s+date\s+is)\b|今天是|当前日期",
    re.I,
)

_PLACE_BRACKET = re.compile(r"\[(?:Location|Place|地点|位置)\s*[:：]\s*([^\]]{1,48})\]", re.I)
_PLACE_LINE = re.compile(r"(?:^|\n)\s*(?:Location|Place|地点|位置)\s*[:：]\s*([^\n]{1,48})", re.I)
_PLACE_EN = re.compile(
    r"\b(?:I'm|I am|we're|we are|currently|arrived|staying|based|living|located)\s+"
    r"(?:in|at)\s+(?:the\s+)?([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+){0,2})"
)
_PLACE_ZH = re.compile(
    r"(?:我在|我目前在|我现在在|到达|抵达|来到|住在|身处)([\u4e00-\u9fff]{2,8})(?=[，。！？；,\.!?\s]|$)"
)
_DEPART_CUE = re.compile(
    r"\b(?:left\s+(?:the\s+)?(?:city|office|hotel|airport|conference|town)|"
    r"back\s+(?:online|home|remote)|returned\s+home|"
    r"on\s+(?:a\s+)?(?:zoom|video|phone)\s+call|virtual\s+meeting)\b|"
    r"离开|回到线上|线上会议|远程沟通|已回家|返程",
    re.I,
)

_PLACE_STOP_EN = frozenset(
    {
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "user",
        "assistant",
        "morning",
        "afternoon",
        "evening",
        "night",
        "progress",
        "general",
        "detail",
        "touch",
        "mind",
        "time",
        "fact",
        "place",
        "order",
        "case",
        "way",
        "total",
        "advance",
        "part",
        "charge",
        "focus",
        "short",
        "person",
        "trouble",
        "love",
        "front",
        "line",
        "sync",
        "check",
        "python",
        "flask",
        "react",
        "sql",
        "api",
        "asana",
        "trello",
        "jira",
        "zoom",
        "slack",
        "google",
        "headspace",
        "postgresql",
        "postgres",
        "sqlite",
        "mysql",
        "mongodb",
        "redis",
        "docker",
        "kubernetes",
        "github",
        "gitlab",
        "linux",
        "ubuntu",
        "windows",
        "macos",
        "django",
        "fastapi",
        "javascript",
        "typescript",
        "aws",
        "azure",
        "gcp",
        "home",
        "work",
        "school",
        "bed",
        "office",
    }
)
_PLACE_STOP_ZH = frozenset(
    {
        "这里",
        "那里",
        "哪里",
        "线上",
        "网上",
        "电话里",
        "考虑",
        "思考",
        "准备",
        "尝试",
        "努力",
        "工作",
        "学习",
        "开会",
        "家",
        "公司",
        "学校",
    }
)


@dataclass(frozen=True)
class ContextFrame:
    """Coordinate snapshot along time and expirable place axes."""

    source: str = ""
    doc: str = ""
    seq: int = 0
    time_value: str | None = None
    time_mode: str = "unknown"
    time_source: str | None = None
    place_value: str | None = None
    place_mode: str = "unknown"
    place_source: str | None = None
    place_ttl: int = 0
    depth: int = 0
    parent_source: str | None = None

    def is_empty(self) -> bool:
        return (
            self.time_mode == "unknown"
            and self.place_mode == "unknown"
            and self.depth == 0
        )

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "doc": self.doc,
            "seq": self.seq,
            "time_value": self.time_value,
            "time_mode": self.time_mode,
            "time_source": self.time_source,
            "place_value": self.place_value,
            "place_mode": self.place_mode,
            "place_source": self.place_source,
            "place_ttl": self.place_ttl,
            "depth": self.depth,
            "parent_source": self.parent_source,
        }


def format_frame_tag(frame: ContextFrame | dict | None) -> str:
    """Render a compact single-line frame tag for tool output headers."""
    if frame is None:
        return ""
    data = frame.to_dict() if isinstance(frame, ContextFrame) else frame
    t_mode = data.get("time_mode") or "unknown"
    t_val = data.get("time_value")
    p_mode = data.get("place_mode") or "unknown"
    p_val = data.get("place_value")
    depth = int(data.get("depth") or 0)
    if t_mode == "unknown" and p_mode == "unknown" and depth == 0:
        return ""
    parts = []
    if depth > 0:
        parts.append(f"d={depth}")
    parts.append(f"time={t_mode}({t_val})" if t_val and t_mode != "unknown" else "time=unknown")
    parts.append(f"place={p_mode}({p_val})" if p_val and p_mode != "unknown" else "place=unknown")
    parent = data.get("parent_source")
    if depth > 0 and parent:
        parts.append(f"parent={parent}")
    return "[frame: " + " ".join(parts) + "]"


def _valid_ymd(year: int, month: int, day: int | None) -> str | None:
    if not (1900 <= year <= 2100 and 1 <= month <= 12):
        return None
    if day is None:
        return f"{year:04d}-{month:02d}"
    try:
        validated = date(year, month, day)
    except ValueError:
        return None
    return validated.isoformat()


def _parse_date(text: str) -> str | None:
    if m := _ISO_DATE.search(text):
        return _valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if m := _MDY_DATE.search(text):
        return _valid_ymd(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
    if m := _DMY_DATE.search(text):
        return _valid_ymd(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    if m := _CJK_DATE.search(text):
        day = int(m.group(3)) if m.group(3) else None
        return _valid_ymd(int(m.group(1)), int(m.group(2)), day)
    if m := _MY_DATE.search(text):
        return _valid_ymd(int(m.group(2)), _MONTHS[m.group(1).lower()], None)
    return None


def _extract_time_signals(body: str) -> tuple[str | None, list[tuple[str, bool]]]:
    """Return (explicit_anchor_date, [(inline_date, is_flashback), ...])."""
    anchor = None
    for pat in (_ANCHOR_BRACKET, _ANCHOR_LINE):
        if m := pat.search(body[:400]):
            parsed = _parse_date(m.group(1))
            if parsed:
                anchor = parsed
                break
    inline: list[tuple[str, bool]] = []
    seen_spans: list[tuple[int, int]] = []
    for pat, kind in (
        (_ISO_DATE, "iso"),
        (_MDY_DATE, "mdy"),
        (_DMY_DATE, "dmy"),
        (_CJK_DATE, "cjk"),
    ):
        for m in pat.finditer(body):
            s, e = m.span()
            if any(a <= s and e <= b for a, b in seen_spans):
                continue
            seen_spans.append((s, e))
            if kind == "iso":
                date_val = _valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            elif kind == "mdy":
                date_val = _valid_ymd(
                    int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))
                )
            elif kind == "dmy":
                date_val = _valid_ymd(
                    int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1))
                )
            else:
                date_val = _valid_ymd(
                    int(m.group(1)), int(m.group(2)), int(m.group(3)) if m.group(3) else None
                )
            if not date_val:
                continue
            prefix_start = max(0, s - 96)
            prefix = body[prefix_start:s]
            sent_break = max(prefix.rfind("."), prefix.rfind("!"), prefix.rfind("?"), prefix.rfind("\n"))
            if sent_break >= 0:
                prefix = prefix[sent_break + 1 :]
            # Skip explicit anchor header matches already captured above.
            if anchor and s < 400 and date_val == anchor and re.search(r"anchor|date|日期|时间", prefix, re.I):
                continue
            if _PAST_CUE.search(prefix):
                inline.append((date_val, True))
            elif _CURRENT_DATE_CUE.search(prefix) and not _FUTURE_OR_RANGE_CUE.search(prefix):
                inline.append((date_val, False))
            elif not _FUTURE_OR_RANGE_CUE.search(prefix):
                # Only allow non-goal inline dates when clearly narrative current-day prose.
                if re.search(r"\b(?:on|this|updated|as\s+of)\s*$", prefix, re.I) or "日" in m.group(0):
                    inline.append((date_val, False))
    return anchor, inline


def _clean_place(raw: str, *, is_header: bool = False) -> str | None:
    cleaned = re.sub(r"\s+", " ", raw.strip(" .,;:!?\"'()[]"))
    if not cleaned:
        return None
    low = cleaned.lower()
    if low in _PLACE_STOP_EN or cleaned in _PLACE_STOP_ZH:
        return None
    if not is_header:
        tokens = low.split()
        if any(tok in _PLACE_STOP_EN for tok in tokens) and len(tokens) == 1:
            return None
        if len(cleaned) < 2 or len(cleaned) > 40:
            return None
    return cleaned[:48]


def _extract_place_signal(body: str) -> tuple[str | None, bool]:
    """Return (explicit_place_or_None, saw_departure_cue)."""
    for pat in (_PLACE_BRACKET, _PLACE_LINE):
        if m := pat.search(body[:400]):
            place = _clean_place(m.group(1), is_header=True)
            if place:
                return place, False
    depart_pos = -1
    for m in _DEPART_CUE.finditer(body):
        depart_pos = max(depart_pos, m.start())
    best_place = None
    best_pos = -1
    for pat in (_PLACE_EN, _PLACE_ZH):
        for m in pat.finditer(body):
            candidate = _clean_place(m.group(1), is_header=False)
            if candidate and m.start() >= best_pos:
                best_place = candidate
                best_pos = m.start()
    if best_place and best_pos > depart_pos:
        return best_place, False
    return None, depart_pos >= 0


def _compare_dates(a: str, b: str) -> int:
    """Compare normalized YYYY[-MM[-DD]] prefix-safely."""
    n = min(len(a), len(b))
    if a[:n] < b[:n]:
        return -1
    if a[:n] > b[:n]:
        return 1
    return (len(a) > len(b)) - (len(a) < len(b))


class FrameStack:
    """Switchable stack of multi-axis context frames."""

    def __init__(self, place_ttl: int = DEFAULT_PLACE_TTL) -> None:
        self.place_ttl = max(0, int(place_ttl))
        self.stack: list[ContextFrame] = []

    def current(self) -> ContextFrame:
        return self.stack[-1] if self.stack else ContextFrame()

    def push(self, frame: ContextFrame, *, parent_source: str | None = None) -> ContextFrame:
        parent = (self.current().source or None) if parent_source is None else parent_source
        nested = ContextFrame(
            source=frame.source,
            doc=frame.doc,
            seq=frame.seq,
            time_value=frame.time_value,
            time_mode=frame.time_mode,
            time_source=frame.time_source,
            place_value=frame.place_value,
            place_mode=frame.place_mode,
            place_source=frame.place_source,
            place_ttl=frame.place_ttl,
            depth=len(self.stack),
            parent_source=parent,
        )
        self.stack.append(nested)
        return nested

    def pop(self) -> ContextFrame | None:
        if len(self.stack) > 1:
            return self.stack.pop()
        return None

    def advance_chunk(self, source: str, doc: str, seq: int, body: str) -> ContextFrame:
        """Advance the frame stack across one ordered chunk inside a document."""
        # Pop any prior nested flashback aside before evaluating the next chunk.
        while len(self.stack) > 1:
            self.stack.pop()
        base = self.current()
        if not self.stack or base.doc != doc:
            base = ContextFrame(source=source, doc=doc, seq=seq)
            self.stack = [base]
        prev_source = base.source if base.source != source else None

        anchor, inline_dates = _extract_time_signals(body)
        place, departed = _extract_place_signal(body)

        t_val, t_mode, t_src = base.time_value, base.time_mode, base.time_source
        date_changed = False
        flashback_date = None
        if anchor:
            date_changed = bool(t_val and anchor != t_val)
            t_val, t_mode, t_src = anchor, "exact", source
        else:
            advanced = False
            for d_val, is_flashback in inline_dates:
                if is_flashback or (t_val and _compare_dates(d_val, t_val) < 0):
                    if flashback_date is None and (not t_val or _compare_dates(d_val, t_val) < 0):
                        flashback_date = d_val
                    continue
                if not t_val or _compare_dates(d_val, t_val) >= 0:
                    if t_val and d_val != t_val:
                        date_changed = True
                    t_val, t_mode, t_src = d_val, "exact", source
                    advanced = True
            if not advanced and t_val:
                t_mode = "after"

        # Place axis expires on date jump, departure cue, or TTL exhaustion.
        if place:
            p_val, p_mode, p_src, p_ttl = place, "exact", source, self.place_ttl
        elif departed or date_changed or base.place_mode != "exact" or base.place_ttl <= 0:
            p_val, p_mode, p_src, p_ttl = None, "unknown", None, 0
        else:
            p_val = base.place_value
            p_mode = "exact"
            p_src = base.place_source
            p_ttl = base.place_ttl - 1

        mainline = ContextFrame(
            source=source,
            doc=doc,
            seq=seq,
            time_value=t_val,
            time_mode=t_mode,
            time_source=t_src,
            place_value=p_val,
            place_mode=p_mode,
            place_source=p_src,
            place_ttl=p_ttl,
            depth=0,
            parent_source=None,
        )
        self.stack[0] = mainline

        if flashback_date:
            aside_place = place if place else None
            return self.push(
                ContextFrame(
                    source=source,
                    doc=doc,
                    seq=seq,
                    time_value=flashback_date,
                    time_mode="exact",
                    time_source=source,
                    place_value=aside_place,
                    place_mode="exact" if aside_place else "unknown",
                    place_source=source if aside_place else None,
                    place_ttl=0,
                ),
                parent_source=prev_source,
            )
        return mainline


def build_document_frames(
    graph,
    docs=None,
    *,
    place_ttl: int = DEFAULT_PLACE_TTL,
) -> dict[str, int]:
    """Compute and persist ``chunk_frames`` for ordered documents without LLM calls."""
    if not graph.store.has_table("chunk_frames"):
        raise RuntimeError("Database is read-only or missing chunk_frames table")
    with graph.lock:
        if docs is None:
            raw_rows = graph.store.rows(
                """SELECT d.id, d.universe, d.doc, d.chunk, l.pos, d.body
                   FROM documents d
                   LEFT JOIN source_locations l ON l.source=d.id"""
            )
        else:
            doc_list = list(dict.fromkeys(docs))
            if not doc_list:
                return {}
            marks = ",".join("?" for _ in doc_list)
            raw_rows = graph.store.rows(
                f"""SELECT d.id, d.universe, d.doc, d.chunk, l.pos, d.body
                    FROM documents d
                    LEFT JOIN source_locations l ON l.source=d.id
                    WHERE d.doc IN ({marks})""",
                *doc_list,
            )
        grouped: dict[tuple[str, str], list[tuple]] = {}
        for row in raw_rows:
            grouped.setdefault((row[1], row[2]), []).append(row)
        stats: dict[str, int] = {}
        rows_to_write: list[tuple] = []
        for (universe, doc), items in grouped.items():
            items.sort(
                key=lambda r: (
                    0 if r[4] is not None else 1,
                    r[4] if r[4] is not None else 0,
                    int(r[3]) if str(r[3]).isdigit() else 10**9,
                    str(r[3]),
                    r[0],
                )
            )
            stack = FrameStack(place_ttl=place_ttl)
            for seq, (source_id, _u, _d, _c, _pos, body) in enumerate(items):
                frame = stack.advance_chunk(source_id, doc, seq, body)
                rows_to_write.append(
                    (
                        frame.source,
                        universe,
                        frame.doc,
                        frame.seq,
                        frame.time_value,
                        frame.time_mode,
                        frame.time_source,
                        frame.place_value,
                        frame.place_mode,
                        frame.place_source,
                        frame.place_ttl,
                        frame.depth,
                        frame.parent_source,
                    )
                )
            stats[doc] = len(items)
        with graph.store.write() as db:
            db.executemany(
                """INSERT OR REPLACE INTO chunk_frames(
                       source, universe, doc, seq,
                       time_value, time_mode, time_source,
                       place_value, place_mode, place_source, place_ttl,
                       depth, parent_source
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows_to_write,
            )
    return stats


def _row_to_frame(r: tuple) -> ContextFrame:
    return ContextFrame(
        source=r[0],
        doc=r[1],
        seq=int(r[2]),
        time_value=r[3],
        time_mode=r[4],
        time_source=r[5],
        place_value=r[6],
        place_mode=r[7],
        place_source=r[8],
        place_ttl=int(r[9]),
        depth=int(r[10]),
        parent_source=r[11],
    )


def frame_for_source(store, source_id: str) -> ContextFrame | None:
    """Return persisted context frame for one document chunk, or None."""
    if not source_id or not store.has_table("chunk_frames"):
        return None
    rows = store.rows(
        """SELECT source, doc, seq, time_value, time_mode, time_source,
                  place_value, place_mode, place_source, place_ttl,
                  depth, parent_source
           FROM chunk_frames WHERE source=?""",
        source_id,
    )
    return _row_to_frame(rows[0]) if rows else None


def frames_for_sources(store, source_ids) -> dict[str, ContextFrame]:
    """Batch-load persisted context frames for multiple document chunk IDs."""
    ids = list(dict.fromkeys(s for s in source_ids if s))
    if not ids or not store.has_table("chunk_frames"):
        return {}
    out: dict[str, ContextFrame] = {}
    for i in range(0, len(ids), 500):
        batch = ids[i : i + 500]
        marks = ",".join("?" for _ in batch)
        for r in store.rows(
            f"""SELECT source, doc, seq, time_value, time_mode, time_source,
                       place_value, place_mode, place_source, place_ttl,
                       depth, parent_source
                FROM chunk_frames WHERE source IN ({marks})""",
            *batch,
        ):
            out[r[0]] = _row_to_frame(r)
    return out
