"""Derived source catalog (docs + structural segments) over immutable originals.

Never modifies ``originals``, ``documents``, or the entity-fact bipartite graph.
Delegates document segmentation to a pluggable ``SourceAdapter`` (default:
``GenericTextAdapter``), keeping ``mcs.core`` free of dataset-specific dialogue
syntax while giving ``recall()`` ordered pagination, role/keyword filtering,
derived checkpoint visibility, and explicit coverage tracking.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from mcs.stores.graph_store import REALITY, digest

from .adapters import (
    GenericTextAdapter,
    SourceAdapter,
    SourceUnit,
    make_preview,
    natural_key,
    reconstruct_document,
)
from .frames import FrameStack
from .provenance import record_preview
from .summaries import list_checkpoints

_TERMS = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+", re.I)
_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "are",
        "but",
        "not",
        "you",
        "all",
        "can",
        "had",
        "her",
        "was",
        "one",
        "our",
        "out",
        "has",
        "his",
        "how",
        "its",
        "may",
        "new",
        "now",
        "old",
        "see",
        "two",
        "way",
        "who",
        "did",
        "get",
        "with",
        "that",
        "this",
        "from",
        "what",
        "when",
        "where",
        "which",
        "about",
        "into",
        "over",
        "then",
        "them",
        "they",
        "have",
        "been",
        "were",
        "will",
        "would",
        "could",
        "should",
    }
)


@dataclass(frozen=True)
class RawSegment:
    """One unbroken structural segment in a document's character space."""

    start: int
    end: int
    speaker: str | None
    turn_id: int | None
    session_time: str | None
    time_mode: str
    preview: str


def _terms(text: str) -> set[str]:
    out: set[str] = set()
    for word in _TERMS.findall(text.lower()):
        if word.isascii() or len(word) < 2:
            if len(word) >= 2 and word not in _STOP:
                out.add(word)
        else:
            out.update(word[i : i + 2] for i in range(len(word) - 1))
    return out


def segment_document(
    text: str,
    adapter: SourceAdapter | None = None,
) -> list[RawSegment]:
    """Segment a document via ``adapter`` (default: ``GenericTextAdapter``)."""
    active_adapter = adapter or GenericTextAdapter()
    units = active_adapter.segment(text)
    stack = FrameStack()
    segments: list[RawSegment] = []
    for index, unit in enumerate(units):
        frame = stack.advance_chunk(
            "",
            "",
            index,
            anchor_time=unit.anchor_time,
            place=unit.place,
            departed=unit.departed,
            depth=unit.depth,
            unit=index,
        )
        segments.append(
            RawSegment(
                start=unit.start,
                end=unit.end,
                speaker=unit.role,
                turn_id=unit.seq_id,
                session_time=frame.time_value,
                time_mode=frame.time_mode,
                preview=unit.preview or make_preview(text[unit.start : unit.end]),
            )
        )
    return segments


def build_source_catalog(
    graph,
    docs: Sequence[str] | None = None,
    *,
    universe: str = REALITY,
    adapter: SourceAdapter | None = None,
) -> dict[str, int]:
    """Derive ``source_docs`` and ``source_segments`` from stored originals/chunks."""
    if graph.store.readonly:
        raise PermissionError("Database is opened in read-only mode")
    if not graph.store.has_table("source_docs") or not graph.store.has_table("source_segments"):
        raise RuntimeError("Database is missing the source catalog tables")
    active_adapter = adapter or GenericTextAdapter()
    with graph.lock:
        all_docs = sorted(
            (
                r[0]
                for r in graph.store.rows(
                    "SELECT DISTINCT doc FROM documents WHERE universe=?", universe
                )
            ),
            key=natural_key,
        )
        seq_map = {d: i + 1 for i, d in enumerate(all_docs)}
        if docs is None:
            doc_names = all_docs
        else:
            wanted = set(docs)
            doc_names = [d for d in all_docs if d in wanted]
        doc_rows = []
        seg_rows = []
        doc_keys = []
        counts: dict[str, int] = {}
        for doc in doc_names:
            oid, title, full_text, chunk_spans = reconstruct_document(graph.store, universe, doc)
            if not chunk_spans:
                continue
            doc_key = digest("doc", universe, doc)
            doc_seq = seq_map[doc]
            segments = segment_document(full_text, adapter=active_adapter)
            first_time = next((s.session_time for s in segments if s.session_time), None)
            first_mode = next((s.time_mode for s in segments if s.session_time), "unknown")
            first_src = chunk_spans[0][0] if first_time else None
            doc_rows.append(
                (
                    doc_key,
                    universe,
                    doc,
                    oid,
                    doc_seq,
                    title[:120],
                    len(full_text),
                    len(segments),
                    first_time,
                    first_mode,
                    first_src,
                )
            )
            doc_keys.append(doc_key)
            for seg_seq, seg in enumerate(segments, 1):
                overlapping = [
                    sid for sid, cs, ce in chunk_spans if cs < seg.end and ce > seg.start
                ]
                if not overlapping:
                    overlapping = [chunk_spans[0][0]]
                seg_id = digest("seg", universe, doc, str(seg_seq))[:16]
                seg_rows.append(
                    (
                        f"GSEG{seg_id}",
                        universe,
                        doc_key,
                        doc,
                        oid,
                        doc_seq,
                        seg_seq,
                        seg.speaker,
                        seg.turn_id,
                        seg.start,
                        seg.end,
                        overlapping[0],
                        json.dumps(overlapping),
                        seg.session_time,
                        seg.time_mode,
                        seg.preview,
                    )
                )
            counts[doc] = len(segments)
        with graph.store.write() as db:
            for dk in doc_keys:
                db.execute("DELETE FROM source_segments WHERE doc_key=?", (dk,))
                db.execute("DELETE FROM source_docs WHERE doc_key=?", (dk,))
            db.executemany(
                """INSERT INTO source_docs(
                       doc_key, universe, doc, original, doc_seq, title, char_len,
                       seg_count, session_time, time_mode, time_source
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                doc_rows,
            )
            db.executemany(
                """INSERT INTO source_segments(
                       id, universe, doc_key, doc, original, doc_seq, seg_seq,
                       speaker, turn_id, char_start, char_end, first_source,
                       sources_json, session_time, time_mode, preview
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                seg_rows,
            )
    return counts


def _load_doc_bodies(store, universe: str, docs: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for doc in docs:
        if doc in out:
            continue
        _oid, _title, full_text, _spans = reconstruct_document(store, universe, doc)
        out[doc] = full_text
    return out


def catalog_summary(store, universe: str = REALITY) -> list[dict]:
    """Return ordered document/session catalog entries if available."""
    if not store.has_table("source_docs"):
        return []
    rows = store.rows(
        """SELECT doc_seq, doc, title, char_len, seg_count, session_time, time_mode, original
           FROM source_docs WHERE universe=? ORDER BY doc_seq""",
        universe,
    )
    return [
        {
            "doc_seq": int(r[0]),
            "doc": r[1],
            "title": r[2],
            "char_len": int(r[3]),
            "seg_count": int(r[4]),
            "session_time": r[5],
            "time_mode": r[6],
            "original": r[7],
        }
        for r in rows
    ]


def units_for_span(store, span: dict) -> list[SourceUnit]:
    """Clip catalog units to an observed body. Return only relative offsets and metadata."""
    if not store.has_table("source_segments"):
        return []
    rows = store.rows(
        """SELECT d.universe, d.doc, l.pos FROM documents d
           LEFT JOIN source_locations l ON l.source=d.id WHERE d.id=?""",
        span["source"],
    )
    if not rows:
        return []
    universe, doc, pos = rows[0]
    if span["coordinates"] == "chunk" and pos is None:
        return []  # No trusted chunk-to-document translation.
    base = pos if span["coordinates"] == "chunk" else 0
    start, end = base + span["start"], base + span["end"]
    return [
        SourceUnit(
            start=max(start, a) - start,
            end=min(end, b) - start,
            role=speaker,
            seq_id=turn,
            anchor_time=stamp if mode != "unknown" else None,
        )
        for a, b, speaker, turn, stamp, mode in store.rows(
            """SELECT char_start, char_end, speaker, turn_id, session_time, time_mode
               FROM source_segments WHERE universe=? AND doc=? AND char_end>? AND char_start<?
               ORDER BY char_start""",
            universe, doc, start, end,
        )
    ]


def doc_seq_for_sources(store, source_ids: Sequence[str]) -> dict[str, dict]:
    """Map source chunk IDs to ``{doc, doc_seq, total_docs, session_time, time_mode}``."""
    ids = list(dict.fromkeys(s for s in source_ids if s))
    if not ids or not store.has_table("source_docs"):
        return {}
    out: dict[str, dict] = {}
    totals: dict[str, int] = {}
    for i in range(0, len(ids), 500):
        batch = ids[i : i + 500]
        marks = ",".join("?" for _ in batch)
        for sid, universe, doc, doc_seq, session_time, time_mode in store.rows(
            f"""SELECT d.id, d.universe, d.doc, sd.doc_seq, sd.session_time, sd.time_mode
                FROM documents d
                JOIN source_docs sd ON sd.universe=d.universe AND sd.doc=d.doc
                WHERE d.id IN ({marks})""",
            *batch,
        ):
            if universe not in totals:
                totals[universe] = int(
                    store.rows("SELECT COUNT(*) FROM source_docs WHERE universe=?", universe)[0][0]
                )
            out[sid] = {
                "doc": doc,
                "doc_seq": int(doc_seq),
                "total_docs": totals[universe],
                "session_time": session_time,
                "time_mode": time_mode,
            }
    return out


def format_catalog(
    store,
    *,
    universe: str = REALITY,
    order: str = "asc",
    offset: int = 0,
    limit: int = 20,
    include_checkpoints: bool = True,
) -> tuple[str, list[str]]:
    """Render ordered document overview with optional derived checkpoints."""
    entries = catalog_summary(store, universe)
    if not entries:
        return "(source catalog not built; call build_catalog() or use view='chunks')", []
    if order == "desc":
        entries = list(reversed(entries))
    total = len(entries)
    page = entries[offset : offset + limit]
    if not page:
        return f"(no catalog entries at offset={offset}; total={total})", []
    lines = [
        f"[catalog {offset + 1}-{offset + len(page)}/{total} | order={order} | "
        "omit doc with query='<topic>' (or speaker='<role>') to scan all docs in order, or pass doc='<doc_seq>']"
    ]
    checkpoints_by_doc: dict[str, list[dict]] = {}
    if include_checkpoints:
        for cp in list_checkpoints(store, universe=universe):
            if cp.get("doc"):
                checkpoints_by_doc.setdefault(cp["doc"], []).append(cp)
    obs_ids: list[str] = []
    for item in page:
        first = store.rows(
            "SELECT first_source FROM source_segments WHERE universe=? AND doc=? ORDER BY seg_seq LIMIT 1",
            universe,
            item["doc"],
        )
        sid = first[0][0] if first else ""
        if sid:
            obs_ids.append(sid)
            record_preview(sid, item["title"])
        t_tag = (
            f"time={item['time_mode']}({item['session_time']})"
            if item["session_time"] and item["time_mode"] != "unknown"
            else "time=unknown"
        )
        src_tag = f" [id:{sid}]" if sid else ""
        doc_cps = checkpoints_by_doc.get(item["doc"], [])
        cp_tag = f" | {len(doc_cps)} checkpoints" if doc_cps else ""
        lines.append(
            f"[doc:{item['doc_seq']}]{src_tag} {item['title']} | {t_tag} | "
            f"{item['seg_count']} segments | {item['char_len']} chars{cp_tag}"
        )
        for cp in doc_cps[:6]:
            cover = f" ({len(cp['sources'])} chunks)" if cp["sources"] else ""
            lines.append(
                f"  [derived checkpoint {cp['id']}]{cover} {cp['label']}: "
                f"{make_preview(cp['content'], 160)}"
            )
    if offset + len(page) < total:
        lines.append(f"[next offset={offset + len(page)}]")
    return "\n".join(lines), obs_ids


def read_segment_with_span(
    store, seg_ref: str, *, universe: str = REALITY
) -> tuple[str, str | None, dict]:
    """Return ``(rendered_text, first_source, span_meta)`` for ``seg:DOC.SEG`` or ``GSEG...``."""
    if not store.has_table("source_segments"):
        raise KeyError(seg_ref)
    ref = str(seg_ref).strip()
    if ref.startswith("seg:"):
        ref = ref[4:]
    if "." in ref:
        left, right = ref.split(".", 1)
        if left.isdigit() and right.isdigit():
            found = store.rows(
                """SELECT doc, doc_seq, seg_seq, speaker, turn_id, char_start, char_end,
                          first_source, sources_json, session_time, time_mode
                   FROM source_segments
                   WHERE universe=? AND doc_seq=? AND seg_seq=?""",
                universe,
                int(left),
                int(right),
            )
        else:
            found = []
    else:
        found = store.rows(
            """SELECT doc, doc_seq, seg_seq, speaker, turn_id, char_start, char_end,
                      first_source, sources_json, session_time, time_mode
               FROM source_segments WHERE id=?""",
            ref,
        )
    if not found:
        raise KeyError(seg_ref)
    doc, doc_seq, seg_seq, spk, turn_id, cs, ce, first_src, sources_json, s_time, t_mode = found[0]
    _oid, _title, full_text, _spans = reconstruct_document(store, universe, doc)
    raw_slice = full_text[int(cs) : int(ce)]
    lead_ws = len(raw_slice) - len(raw_slice.lstrip())
    text = raw_slice.strip()
    actual_start = int(cs) + lead_ws
    try:
        parsed_sources = json.loads(sources_json) if sources_json else []
    except ValueError:
        parsed_sources = []
    sources = [s for s in parsed_sources if isinstance(s, str) and s]
    if first_src and first_src not in sources:
        sources.insert(0, first_src)
    tags = []
    if turn_id is not None:
        tags.append(f"#{turn_id}")
    if spk:
        tags.append(spk)
    if s_time and t_mode != "unknown":
        tags.append(f"{t_mode}({s_time})")
    tag_str = ("[" + " | ".join(tags) + "] ") if tags else ""
    header = f"[seg:{doc_seq}.{seg_seq}] [id:{first_src}] {doc} {tag_str}\n"
    chunk_val = ""
    ver_val = None
    doc_name = doc
    if first_src:
        loc_rows = store.rows(
            """SELECT d.chunk, o.version, o.name
               FROM documents d
               LEFT JOIN source_locations l ON l.source=d.id
               LEFT JOIN originals o ON o.id=l.original
               WHERE d.id=?""",
            first_src,
        )
        if loc_rows:
            chunk_val = loc_rows[0][0] or ""
            ver_val = loc_rows[0][1]
            if loc_rows[0][2]:
                doc_name = loc_rows[0][2]
    meta = {
        "doc": doc,
        "document": doc_name,
        "chunk": chunk_val,
        "version": ver_val,
        "start": actual_start,
        "end": actual_start + len(text),
        "body": text,
        "offset": len(header),
        "sources": sources,
    }
    return header + text, first_src, meta


def read_segment(store, seg_ref: str, *, universe: str = REALITY) -> tuple[str, str | None]:
    """Return full unbroken segment text for ``seg:DOC.SEG`` or ``GSEG...``."""
    rendered, first_src, _meta = read_segment_with_span(store, seg_ref, universe=universe)
    return rendered, first_src


def format_segments(
    store,
    *,
    universe: str = REALITY,
    order: str = "asc",
    offset: int = 0,
    limit: int = 12,
    doc: str | None = None,
    speaker: str | None = None,
    query: str | None = None,
    page_chars: int = 2750,
) -> tuple[str, list[str]]:
    """Query ordered segments with role, doc, and keyword filters within ``page_chars``."""
    if not store.has_table("source_segments"):
        return "(source catalog not built; call build_catalog() or use view='chunks')", []
    clauses = ["universe=?"]
    params: list = [universe]
    if doc is not None and str(doc).strip():
        dval = str(doc).strip()
        if dval.startswith("S"):
            found = store.rows(
                "SELECT doc FROM documents WHERE universe=? AND id=?", universe, dval
            )
            if found:
                dval = found[0][0]
        if dval.isdigit():
            clauses.append("doc_seq=?")
            params.append(int(dval))
        else:
            clauses.append("(doc=? OR doc LIKE ?)")
            params.extend([dval, f"%{dval}%"])
    if speaker is not None and str(speaker).strip():
        clauses.append("lower(coalesce(speaker,'')) LIKE ?")
        params.append(f"%{str(speaker).strip().lower()}%")
    direction = "DESC" if order == "desc" else "ASC"
    sql = (
        "SELECT doc, doc_seq, seg_seq, speaker, turn_id, char_start, char_end, "
        "first_source, session_time, time_mode, preview "
        f"FROM source_segments WHERE {' AND '.join(clauses)} "
        f"ORDER BY doc_seq {direction}, seg_seq {direction}"
    )
    rows = store.rows(sql, *params)
    if not rows:
        return "(none)", []
    q_text = query.strip() if isinstance(query, str) and query.strip() else ""
    if q_text:
        q_terms = _terms(q_text)
        q_low = q_text.lower()
        bodies = _load_doc_bodies(store, universe, {r[0] for r in rows})
        filtered = []
        for r in rows:
            full = bodies.get(r[0], "")
            seg_text = full[int(r[5]) : int(r[6])]
            low = seg_text.lower()
            if q_low in low or (q_terms and q_terms.issubset(_terms(seg_text))):
                filtered.append(r)
        if not filtered and len(q_terms) > 1:
            # Soft fallback: require at least half of query terms when exact AND matches nothing.
            need = max(1, (len(q_terms) + 1) // 2)
            filtered = [
                r
                for r in rows
                if len(_terms(bodies.get(r[0], "")[int(r[5]) : int(r[6])]) & q_terms) >= need
            ]
        rows = filtered
    total = len(rows)
    if total == 0:
        return "(none)", []
    total_docs = int(
        store.rows("SELECT COUNT(*) FROM source_docs WHERE universe=?", universe)[0][0]
    )
    char_budget = max(256, int(page_chars))
    prev_limit = 120 if limit > 10 else 220
    header_placeholder = (
        f"[segments {offset + 1}-{offset + min(limit, total - offset)}/{total} | "
        f"docs={total_docs} of {total_docs} | order={order} | read chunk with read_source(S...)]"
    )
    footer_reserve = 32
    used = len(header_placeholder) + footer_reserve
    page_rows = []
    rendered_lines = []
    obs_ids: list[str] = []
    for r in rows[offset : offset + limit]:
        _doc, doc_seq, seg_seq, spk, turn_id, _cs, _ce, first_src, s_time, t_mode, prev = r
        tags = []
        if turn_id is not None:
            tags.append(f"#{turn_id}")
        if spk:
            tags.append(spk)
        if s_time and t_mode != "unknown":
            tags.append(f"{t_mode}({s_time})")
        tag_str = ("[" + "|".join(tags) + "] ") if tags else ""
        snippet = make_preview(prev, prev_limit)
        line = f"[seg:{doc_seq}.{seg_seq}] [id:{first_src}] {tag_str}{snippet}"
        if page_rows and used + len(line) + 1 > char_budget:
            break
        page_rows.append(r)
        rendered_lines.append(line)
        obs_ids.append(first_src)
        record_preview(first_src, tag_str + snippet)
        used += len(line) + 1
    if not page_rows:
        return f"(no segments at offset={offset}; total={total})", []
    covered_docs = sorted({int(r[1]) for r in page_rows})
    doc_span = (
        f"{covered_docs[0]}"
        if len(covered_docs) == 1
        else f"{covered_docs[0]}-{covered_docs[-1]}"
    )
    jump_hint = (
        " | omit doc + add query='<topic>' to jump across all docs"
        if doc is not None and not q_text
        else ""
    )
    header = (
        f"[segments {offset + 1}-{offset + len(page_rows)}/{total} | docs={doc_span} of {total_docs} | "
        f"order={order} | read chunk with read_source(S...){jump_hint}]"
    )
    lines = [header, *rendered_lines]
    if offset + len(page_rows) < total:
        lines.append(f"[next offset={offset + len(page_rows)}]")
    return "\n".join(lines), obs_ids
