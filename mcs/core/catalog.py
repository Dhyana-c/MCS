"""Derived source catalog (docs + utterance/paragraph segments) over immutable originals.

Never modifies ``originals``, ``documents``, or the entity-fact bipartite graph.
Reconstructs exact document/turn/paragraph boundaries from ``originals.body`` and
``source_locations`` so cross-chunk utterances stay whole, multi-turn chunks split
cleanly, and ``recall()`` supports ordered pagination, speaker/subject filtering,
and explicit coverage tracking with zero LLM calls.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from mcs.stores.graph_store import REALITY, digest

from .frames import _ANCHOR_BRACKET, _ANCHOR_LINE, _parse_date

_TURN_LINE = re.compile(
    r"^(?:\[(?:Time\s+Anchor|Date|Timestamp|日期|时间)\s*[:：][^\]]{1,48}\]\s*)?"
    r"\[Turn\s+(\d+)\]\s*([A-Za-z\u4e00-\u9fff][\w .-]{0,24}?)\s*[:：]\s*",
    re.M | re.I,
)
_ROLE_LINE = re.compile(
    r"^(?:\[(?:Time\s+Anchor|Date|Timestamp|日期|时间)\s*[:：][^\]]{1,48}\]\s*)?"
    r"(User|Assistant|System|Human|AI|Speaker\s*\d+|用户|助手)\s*[:：]\s*",
    re.M | re.I,
)
_HEADING_SPLIT = re.compile(r"(?m)(?=^#{1,4}\s+\S)")
_PARA_SPLIT = re.compile(r"\n\s*\n+")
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
    """One unbroken utterance or prose paragraph in a document's character space."""

    start: int
    end: int
    speaker: str | None
    turn_id: int | None
    session_time: str | None
    time_mode: str
    preview: str


def _natural_key(name: str) -> tuple:
    parts = re.split(r"(\d+)", name.lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def _preview(text: str, limit: int = 240) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _explicit_anchor(snippet: str) -> str | None:
    for pat in (_ANCHOR_BRACKET, _ANCHOR_LINE):
        if m := pat.search(snippet[:240]):
            parsed = _parse_date(m.group(1))
            if parsed:
                return parsed
    return None


def _terms(text: str) -> set[str]:
    out: set[str] = set()
    for word in _TERMS.findall(text.lower()):
        if word.isascii() or len(word) < 2:
            if len(word) >= 2 and word not in _STOP:
                out.add(word)
        else:
            out.update(word[i : i + 2] for i in range(len(word) - 1))
    return out


def segment_document(text: str) -> list[RawSegment]:
    """Segment dialogue into whole speaker turns or prose into bounded paragraphs."""
    if not text or not text.strip():
        return []
    matches = list(_TURN_LINE.finditer(text))
    turn_mode = True
    if len(matches) < 2:
        role_matches = list(_ROLE_LINE.finditer(text))
        if len(role_matches) >= 2:
            matches = role_matches
            turn_mode = False
    if len(matches) >= 2:
        segments: list[RawSegment] = []
        cur_time: str | None = None
        cur_mode = "unknown"
        for i, match in enumerate(matches):
            start = match.start()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            chunk = text[start:end]
            anchor = _explicit_anchor(chunk)
            if anchor:
                cur_time, cur_mode = anchor, "exact"
            elif cur_time:
                cur_mode = "after"
            if turn_mode:
                turn_id: int | None = int(match.group(1))
                speaker: str | None = match.group(2).strip()
            else:
                turn_id = None
                speaker = match.group(1).strip()
            segments.append(
                RawSegment(
                    start=start,
                    end=end,
                    speaker=speaker,
                    turn_id=turn_id,
                    session_time=cur_time,
                    time_mode=cur_mode,
                    preview=_preview(chunk[match.end() - start :] or chunk),
                )
            )
        return segments

    # Prose / article fallback: split on headings first, then blank-line paragraphs.
    spans: list[tuple[int, int]] = []
    pos = 0
    blocks = _HEADING_SPLIT.split(text) if "\n#" in text or text.startswith("#") else [text]
    for block in blocks:
        if not block:
            continue
        b_start = pos
        pos += len(block)
        sub_start = 0
        for sep in _PARA_SPLIT.finditer(block):
            seg_end = sep.start()
            if block[sub_start:seg_end].strip():
                spans.append((b_start + sub_start, b_start + seg_end))
            sub_start = sep.end()
        if block[sub_start:].strip():
            spans.append((b_start + sub_start, pos))
    if not spans:
        spans = [(0, len(text))]

    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if merged and (e - s) < 80 and (e - merged[-1][0]) <= 1600:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))

    final_spans: list[tuple[int, int]] = []
    for s, e in merged:
        cur = s
        while e - cur > 2000:
            cut = text.rfind("\n", cur + 800, cur + 2000)
            if cut < 0:
                cut = max(
                    text.rfind(". ", cur + 800, cur + 2000),
                    text.rfind("。", cur + 800, cur + 2000),
                )
                cut = cut + 1 if cut >= 0 else cur + 2000
            final_spans.append((cur, cut))
            cur = cut
        if e > cur and text[cur:e].strip():
            final_spans.append((cur, e))

    segments = []
    cur_time = None
    cur_mode = "unknown"
    for s, e in final_spans:
        chunk = text[s:e]
        anchor = _explicit_anchor(chunk)
        if anchor:
            cur_time, cur_mode = anchor, "exact"
        elif cur_time:
            cur_mode = "after"
        segments.append(
            RawSegment(
                start=s,
                end=e,
                speaker=None,
                turn_id=None,
                session_time=cur_time,
                time_mode=cur_mode,
                preview=_preview(chunk),
            )
        )
    return segments


def _reconstruct_doc(store, universe: str, doc: str) -> tuple[str | None, str, str, list[tuple[str, int, int]]]:
    """Return (original_id, title, full_text, [(source_id, start, end), ...])."""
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
    chunks.sort(
        key=lambda r: (
            0 if r[3] is not None else 1,
            r[3] if r[3] is not None else 0,
            int(r[1]) if str(r[1]).isdigit() else 10**9,
            str(r[1]),
            r[0],
        )
    )
    if orig:
        oid, name, body = orig[0]
        spans: list[tuple[str, int, int]] = []
        cursor = 0
        for sid, _chunk, cbody, pos in chunks:
            start = int(pos) if pos is not None else cursor
            end = start + len(cbody)
            spans.append((sid, start, end))
            cursor = max(cursor, end)
        return oid, (name or doc), body, spans
    parts: list[str] = []
    spans = []
    cursor = 0
    for sid, _chunk, cbody, _pos in chunks:
        start = cursor
        parts.append(cbody)
        cursor += len(cbody)
        spans.append((sid, start, cursor))
    return None, doc, "".join(parts), spans


def build_source_catalog(
    graph,
    docs: Sequence[str] | None = None,
    *,
    universe: str = REALITY,
) -> dict[str, int]:
    """Derive ``source_docs`` and ``source_segments`` from stored originals/chunks."""
    if not graph.store.has_table("source_docs") or not graph.store.has_table("source_segments"):
        raise RuntimeError("Database is read-only or missing source catalog tables")
    with graph.lock:
        if docs is None:
            doc_names = [
                r[0]
                for r in graph.store.rows(
                    "SELECT DISTINCT doc FROM documents WHERE universe=?", universe
                )
            ]
            doc_names.sort(key=_natural_key)
        else:
            existing = {
                r[0]
                for r in graph.store.rows(
                    "SELECT DISTINCT doc FROM documents WHERE universe=?", universe
                )
            }
            # Preserve global natural order across the universe.
            all_docs = sorted(existing, key=_natural_key)
            wanted = set(docs)
            doc_names = [d for d in all_docs if d in wanted]
        seq_map = {
            d: i + 1
            for i, d in enumerate(
                sorted(
                    (
                        r[0]
                        for r in graph.store.rows(
                            "SELECT DISTINCT doc FROM documents WHERE universe=?", universe
                        )
                    ),
                    key=_natural_key,
                )
            )
        }
        doc_rows = []
        seg_rows = []
        doc_keys = []
        counts: dict[str, int] = {}
        for doc in doc_names:
            oid, title, full_text, chunk_spans = _reconstruct_doc(graph.store, universe, doc)
            if not chunk_spans:
                continue
            doc_key = digest("doc", universe, doc)
            doc_seq = seq_map[doc]
            segments = segment_document(full_text)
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
        _oid, _title, full_text, _spans = _reconstruct_doc(store, universe, doc)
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
) -> tuple[str, list[str]]:
    """Render ordered document/session overview with coverage metadata."""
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
        "omit doc with query='<topic>' speaker='User' to scan all docs in order, or pass doc='<doc_seq>']"
    ]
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
        t_tag = (
            f"time={item['time_mode']}({item['session_time']})"
            if item["session_time"] and item["time_mode"] != "unknown"
            else "time=unknown"
        )
        src_tag = f" [id:{sid}]" if sid else ""
        lines.append(
            f"[doc:{item['doc_seq']}]{src_tag} {item['title']} | {t_tag} | "
            f"{item['seg_count']} segments | {item['char_len']} chars"
        )
    if offset + len(page) < total:
        lines.append(f"[next offset={offset + len(page)}]")
    return "\n".join(lines), obs_ids


def read_segment(store, seg_ref: str, *, universe: str = REALITY) -> tuple[str, str | None]:
    """Return full unbroken utterance/paragraph text for ``seg:DOC.SEG`` or ``GSEG...``."""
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
                          first_source, session_time, time_mode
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
                      first_source, session_time, time_mode
               FROM source_segments WHERE id=?""",
            ref,
        )
    if not found:
        raise KeyError(seg_ref)
    doc, doc_seq, seg_seq, spk, turn_id, cs, ce, first_src, s_time, t_mode = found[0]
    _oid, _title, full_text, _spans = _reconstruct_doc(store, universe, doc)
    text = full_text[int(cs) : int(ce)].strip()
    tags = []
    if turn_id is not None:
        tags.append(f"Turn {turn_id}")
    if spk:
        tags.append(spk)
    if s_time and t_mode != "unknown":
        tags.append(f"{t_mode}({s_time})")
    tag_str = ("[" + " | ".join(tags) + "] ") if tags else ""
    header = f"[seg:{doc_seq}.{seg_seq}] [id:{first_src}] {doc} {tag_str}\n"
    return header + text, first_src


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
) -> tuple[str, list[str]]:
    """Query ordered utterances/paragraphs with speaker, doc, and keyword filters."""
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
    # Keep each rendered page comfortably inside Focus projection's 3,000-char
    # non-read_source display cap so pagination offsets always stay visible and accurate.
    char_budget = 2750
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
            tags.append(f"T{turn_id}")
        if spk:
            tags.append(spk)
        if s_time and t_mode != "unknown":
            tags.append(f"{t_mode}({s_time})")
        tag_str = ("[" + "|".join(tags) + "] ") if tags else ""
        snippet = _preview(prev, prev_limit)
        line = f"[seg:{doc_seq}.{seg_seq}] [id:{first_src}] {tag_str}{snippet}"
        if page_rows and used + len(line) + 1 > char_budget:
            break
        page_rows.append(r)
        rendered_lines.append(line)
        obs_ids.append(first_src)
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
