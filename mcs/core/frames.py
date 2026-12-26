"""Multi-axis source context frames (time + expirable place) with stack semantics.

Keeps ``documents`` text and the entity-fact bipartite graph untouched: frames
are derived source-layer coordinates ordered along each document's position
axis. All signals come from structured ``SourceAdapter`` metadata (zero NL
guessing regexes inside ``mcs.core``). Time advances monotonically (``exact`` /
``after`` / ``unknown``) while place expires to ``unknown`` on document
boundaries, date jumps, explicit departures, or TTL exhaustion. Nested frames
(``depth > 0``) push onto the stack and pop back to the enclosing mainline frame.
"""

from __future__ import annotations

from dataclasses import dataclass

from .adapters import GenericTextAdapter, SourceAdapter, SourceUnit, reconstruct_document

DEFAULT_PLACE_TTL = 2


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


def _compare_dates(a: str, b: str) -> int:
    """Compare normalized YYYY[-MM[-DD]] prefix-safely."""
    n = min(len(a), len(b))
    if a[:n] < b[:n]:
        return -1
    if a[:n] > b[:n]:
        return 1
    return (len(a) > len(b)) - (len(a) < len(b))


def _fold_chunk_signals(starting_units: list[SourceUnit]) -> tuple[str | None, str | None, bool, int, str | None]:
    """Fold explicit signals from units starting inside one chunk.

    Returns ``(main_anchor, place, departed, depth, nested_time)``.
    """
    main_anchor: str | None = None
    nested_time: str | None = None
    place: str | None = None
    departed = False
    depth = 0
    for unit in starting_units:
        if unit.depth > 0:
            depth = unit.depth
            if unit.anchor_time:
                nested_time = unit.anchor_time
            if unit.place:
                place = unit.place
                departed = False
            elif unit.departed:
                place = None
                departed = True
            continue
        depth = 0
        nested_time = None
        if unit.anchor_time:
            main_anchor = unit.anchor_time
        if unit.place:
            place = unit.place
            departed = False
        elif unit.departed:
            place = None
            departed = True
    return main_anchor, place, departed, depth, nested_time


class FrameStack:
    """Switchable stack of multi-axis context frames driven by explicit signals."""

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

    def advance_chunk(
        self,
        source: str,
        doc: str,
        seq: int,
        *,
        anchor_time: str | None = None,
        place: str | None = None,
        departed: bool = False,
        depth: int = 0,
        nested_time: str | None = None,
    ) -> ContextFrame:
        """Advance the frame stack across one ordered chunk using explicit signals."""
        # Pop any prior nested aside before evaluating the next mainline chunk.
        while len(self.stack) > 1:
            self.stack.pop()
        base = self.current()
        if not self.stack or base.doc != doc:
            base = ContextFrame(source=source, doc=doc, seq=seq)
            self.stack = [base]
        prev_source = base.source if base.source != source else None

        t_val, t_mode, t_src = base.time_value, base.time_mode, base.time_source
        date_changed = False
        if anchor_time:
            if depth > 0 and nested_time is None:
                nested_time = anchor_time
            elif not t_val or _compare_dates(anchor_time, t_val) >= 0:
                date_changed = bool(t_val and anchor_time != t_val)
                t_val, t_mode, t_src = anchor_time, "exact", source
            elif nested_time is None and depth == 0:
                # Backward explicit timestamp treated as a non-rewinding nested aside.
                nested_time = anchor_time
                depth = 1
        elif t_val:
            t_mode = "after"

        # Place axis expires on date jump, explicit departure, or TTL exhaustion.
        if depth > 0:
            p_val, p_mode, p_src, p_ttl = (
                (base.place_value, base.place_mode, base.place_source, max(0, base.place_ttl - 1))
                if not departed and not date_changed and base.place_mode == "exact" and base.place_ttl > 0
                else (None, "unknown", None, 0)
            )
        elif place:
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

        if depth > 0 or nested_time:
            aside_time = nested_time or t_val
            aside_mode = "exact" if nested_time else t_mode
            aside_place = place if place else None
            return self.push(
                ContextFrame(
                    source=source,
                    doc=doc,
                    seq=seq,
                    time_value=aside_time,
                    time_mode=aside_mode,
                    time_source=source if nested_time else t_src,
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
    adapter: SourceAdapter | None = None,
) -> dict[str, int]:
    """Compute and persist ``chunk_frames`` from structured adapter signals."""
    if not graph.store.has_table("chunk_frames"):
        raise RuntimeError("Database is read-only or missing chunk_frames table")
    active_adapter = adapter or GenericTextAdapter()
    with graph.lock:
        if docs is None:
            targets = graph.store.rows("SELECT DISTINCT universe, doc FROM documents")
        else:
            doc_list = list(dict.fromkeys(docs))
            if not doc_list:
                return {}
            marks = ",".join("?" for _ in doc_list)
            targets = graph.store.rows(
                f"SELECT DISTINCT universe, doc FROM documents WHERE doc IN ({marks})",
                *doc_list,
            )
        stats: dict[str, int] = {}
        rows_to_write: list[tuple] = []
        for universe, doc in targets:
            _oid, _title, full_text, chunk_spans = reconstruct_document(
                graph.store, universe, doc
            )
            if not chunk_spans:
                continue
            units = active_adapter.segment(full_text)
            stack = FrameStack(place_ttl=place_ttl)
            for seq, (source_id, cs, ce) in enumerate(chunk_spans):
                starting = [u for u in units if cs <= u.start < ce]
                main_anchor, place, departed, depth, nested_time = _fold_chunk_signals(starting)
                if not starting:
                    # Continuation chunk inside a nested unit retains its depth without re-anchoring.
                    enclosing = [u for u in units if u.start < ce and u.end > cs]
                    if enclosing and enclosing[-1].depth > 0:
                        depth = enclosing[-1].depth
                frame = stack.advance_chunk(
                    source_id,
                    doc,
                    seq,
                    anchor_time=main_anchor,
                    place=place,
                    departed=departed,
                    depth=depth,
                    nested_time=nested_time,
                )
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
            stats[doc] = len(chunk_spans)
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
