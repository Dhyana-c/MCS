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

from dataclasses import dataclass, replace

from mcs.stores.graph_store import REALITY

from .adapters import GenericTextAdapter, SourceAdapter, reconstruct_document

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
    return 0


class FrameStack:
    """Switchable stack of multi-axis context frames driven by explicit signals.

    Each structural unit of a document advances the stack once. ``owners[i]``
    records which unit produced the aside at ``stack[i]`` (``None`` for the
    mainline frame), so a chunk that continues inside a nested unit can carry
    that unit's frame instead of falling back to the mainline.
    """

    def __init__(self, place_ttl: int = DEFAULT_PLACE_TTL) -> None:
        self.place_ttl = max(0, int(place_ttl))
        self.stack: list[ContextFrame] = []
        self.owners: list[int | None] = []

    def current(self) -> ContextFrame:
        return self.stack[-1] if self.stack else ContextFrame()

    def push(
        self,
        frame: ContextFrame,
        *,
        parent_source: str | None = None,
        depth: int = 1,
        unit: int | None = None,
    ) -> ContextFrame:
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
            depth=max(1, int(depth)),
            parent_source=parent,
        )
        self.stack.append(nested)
        self.owners.append(unit)
        return nested

    def pop(self) -> ContextFrame | None:
        if len(self.stack) > 1:
            self.owners.pop()
            return self.stack.pop()
        return None

    def inside_unit(self, unit: int) -> bool:
        """Whether the active frame is the aside of the nested ``unit``."""
        return len(self.stack) > 1 and self.owners[-1] == unit

    def pop_to_unit(self, unit: int) -> bool:
        """Pop inner nested asides back to ``unit`` when it is still open on the stack."""
        if unit not in self.owners[1:]:
            return False
        while len(self.stack) > 1 and self.owners[-1] != unit:
            self.pop()
        return self.inside_unit(unit)

    def carry(self, source: str, doc: str, seq: int) -> ContextFrame:
        """Re-label the active frame for a chunk that continues the same unit."""
        moved = replace(self.stack[-1], source=source, doc=doc, seq=seq)
        self.stack[-1] = moved
        return moved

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
        unit: int | None = None,
    ) -> ContextFrame:
        """Advance the frame stack across one unit (or one chunk carrying no new signal)."""
        # Leave any aside nested deeper than this unit; a mainline unit leaves all of them.
        level = max(1, depth)
        while len(self.stack) > 1 and (depth == 0 or self.stack[-1].depth > level):
            self.pop()
        if not self.stack or self.stack[0].doc != doc:
            self.stack = [ContextFrame(source=source, doc=doc, seq=seq)]
            self.owners = [None]
        base = self.stack[0]
        top = self.current()
        prev_source = top.source if top.source != source else None
        if depth > 0:
            # A nested unit never advances the mainline; an aside already open at its
            # level is resumed instead of being replaced.
            aside_time = anchor_time or top.time_value
            aside_mode = "exact" if anchor_time else ("after" if aside_time else top.time_mode)
            aside_source = source if anchor_time else top.time_source
            if len(self.stack) > 1 and top.depth == level:
                aside = replace(
                    top,
                    source=source,
                    doc=doc,
                    seq=seq,
                    time_value=aside_time,
                    time_mode=aside_mode,
                    time_source=aside_source,
                )
                if place or departed:
                    aside = replace(
                        aside,
                        place_value=place or None,
                        place_mode="exact" if place else "unknown",
                        place_source=source if place else None,
                    )
                self.stack[-1] = aside
                self.owners[-1] = unit
                return aside
            aside_place = place if place else None
            return self.push(
                ContextFrame(
                    source=source,
                    doc=doc,
                    seq=seq,
                    time_value=aside_time,
                    time_mode=aside_mode,
                    time_source=aside_source,
                    place_value=aside_place,
                    place_mode="exact" if aside_place else "unknown",
                    place_source=source if aside_place else None,
                    place_ttl=0,
                ),
                parent_source=prev_source,
                depth=depth,
                unit=unit,
            )

        t_val, t_mode, t_src = base.time_value, base.time_mode, base.time_source
        date_changed = False
        nested_time = None
        if anchor_time:
            if not t_val or _compare_dates(anchor_time, t_val) >= 0:
                date_changed = bool(t_val and _compare_dates(anchor_time, t_val) > 0)
                # A coarser restatement of the current point never weakens the bound.
                if not t_val or len(anchor_time) >= len(t_val) or date_changed:
                    t_val, t_mode, t_src = anchor_time, "exact", source
            else:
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
        self.owners[0] = None

        if nested_time:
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
                depth=depth,
                unit=unit,
            )
        return mainline


def _chunk_frame(stack, units, source_id, doc, seq, cs, ce):
    """Frame of the chunk ``[cs, ce)``: every unit starting inside it advances the
    stack in order; a chunk with no starting unit continues the unit it sits in."""
    frame = None
    for index, unit in enumerate(units):
        if cs <= unit.start < ce:
            frame = stack.advance_chunk(
                source_id,
                doc,
                seq,
                anchor_time=unit.anchor_time,
                place=unit.place,
                departed=unit.departed,
                depth=unit.depth,
                unit=index,
            )
    if frame is not None:
        return frame
    enclosing = next(
        (i for i in range(len(units) - 1, -1, -1) if units[i].start < cs < units[i].end),
        None,
    )
    if (
        enclosing is not None
        and stack.stack
        and stack.stack[0].doc == doc
        and (stack.inside_unit(enclosing) or stack.pop_to_unit(enclosing))
    ):
        return stack.carry(source_id, doc, seq)
    return stack.advance_chunk(source_id, doc, seq)


def build_document_frames(
    graph,
    docs=None,
    *,
    universe: str = REALITY,
    place_ttl: int = DEFAULT_PLACE_TTL,
    adapter: SourceAdapter | None = None,
) -> dict[str, int]:
    """Compute and persist ``chunk_frames`` for ``universe`` from structured adapter signals."""
    if graph.store.readonly:
        raise PermissionError("Database is opened in read-only mode")
    if not graph.store.has_table("chunk_frames"):
        raise RuntimeError("Database is missing the chunk_frames table")
    active_adapter = adapter or GenericTextAdapter()
    with graph.lock:
        if docs is None:
            targets = graph.store.rows(
                "SELECT DISTINCT doc FROM documents WHERE universe=? ORDER BY doc", universe
            )
        else:
            doc_list = list(dict.fromkeys(docs))
            if not doc_list:
                return {}
            marks = ",".join("?" for _ in doc_list)
            targets = graph.store.rows(
                f"SELECT DISTINCT doc FROM documents WHERE universe=? AND doc IN ({marks}) ORDER BY doc",
                universe,
                *doc_list,
            )
        stats: dict[str, int] = {}
        rows_to_write: list[tuple] = []
        for (doc,) in targets:
            _oid, _title, full_text, chunk_spans = reconstruct_document(graph.store, universe, doc)
            if not chunk_spans:
                continue
            units = active_adapter.segment(full_text)
            stack = FrameStack(place_ttl=place_ttl)
            for seq, (source_id, cs, ce) in enumerate(chunk_spans):
                frame = _chunk_frame(stack, units, source_id, doc, seq, cs, ce)
                if frame.is_empty():
                    continue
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
                "DELETE FROM chunk_frames WHERE universe=? AND doc=?",
                [(universe, doc) for (doc,) in targets],
            )
            db.executemany(
                """INSERT INTO chunk_frames(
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
