"""Immutable document versions and source coordinates. Offsets count Python characters."""

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import NamedTuple

from mcs.stores.graph_store import digest

from .frames import format_frame_tag, frames_for_sources


@dataclass
class Observation:
    ids: list[str] = field(default_factory=list)
    spans: list[dict] = field(default_factory=list)
    neighborhood: tuple[str, ...] = ()
    pages: dict[str, int] = field(default_factory=dict)
    heat: dict[str, float] = field(default_factory=dict)
    source_target: str | None = None
    previews: list[tuple[str, str]] = field(default_factory=list)


_active = ContextVar("source_observation", default=None)


@contextmanager
def capture():
    """Record actual tool results, never IDs embedded in untrusted document text."""
    observation = Observation()
    token = _active.set(observation)
    try:
        yield observation
    finally:
        _active.reset(token)


def neighborhood(keys, lines, pages=None, heat=None):
    active = _active.get()
    if active is not None:
        active.ids.extend(keys)
        active.neighborhood = lines
        active.heat = heat or {}
        if pages and pages.keys() == set(active.ids[1:]):
            active.pages = pages


def capturing():
    return _active.get() is not None


def source_target(node_id):
    active = _active.get()
    if active is not None:
        active.source_target = node_id


def observed(keys):
    active = _active.get()
    if active is not None:
        active.ids.extend(keys)


def record_preview(source: str, text: str) -> None:
    """Bind a rendered preview to its source without making it citable as a read."""
    active = _active.get()
    if active is not None and source and text:
        active.previews.append((source, text))


def record_span(source, document, chunk, coordinates, start, body, offset, version=None):
    active = _active.get()
    if active is None or not body:
        return
    active.ids.append(source)
    active.spans.append(
        dict(
            source=source,
            document=document,
            version=version,
            chunk=chunk,
            coordinates=coordinates,
            start=start,
            end=start + len(body),
            offset=offset,
            digest=hashlib.sha256(body.encode()).hexdigest(),
        )
    )


def matches(span, text, start):
    """Check bounds and the exact passage in a document, chunk or rendered tool result."""
    length = span["end"] - span["start"]
    return bool(
        text
        and 0 <= start < start + length <= len(text)
        and hashlib.sha256(text[start : start + length].encode()).hexdigest() == span["digest"]
    )


def verified_span(store, span):
    """Resolve immutable coordinates without parsing model-visible text."""
    rows = store.rows(
        """SELECT d.doc,d.chunk,d.body,o.body,o.version,o.name
        FROM documents d LEFT JOIN source_locations l ON l.source=d.id
        LEFT JOIN originals o ON o.id=l.original WHERE d.id=?""",
        span["source"],
    )
    if not rows:
        return None
    url, chunk, body, original, version, name = rows[0]
    coords = span["coordinates"]
    if coords not in ("document", "chunk") or span["chunk"] != chunk:
        return None
    if span["version"] is None:
        if span["document"] != url or coords != "chunk":
            return None
    elif (span["document"], span["version"]) != (name, version):
        return None
    text = body if coords == "chunk" else original
    pos, end = span["start"], span["end"]
    if not matches(span, text, pos):
        return None
    return span["source"], url, body, coords, text, pos, text[pos:end]


class Manifest(NamedTuple):
    key: str
    universe: str
    name: str
    version: str
    doc: str
    sha: str
    text: str
    lengths: str
    parts: list[str]


def prepare_manifest(text, name, universe, version, parts):
    sha = hashlib.sha256(text.encode()).hexdigest()
    name = name or sha
    version = version or ""
    key = digest(universe, name, version)
    doc = name if not version else f"{name}#mcs-version={key}"
    lengths = json.dumps([len(p) for p in parts])
    return Manifest(key, universe, name, version, doc, sha, text, lengths, parts)


def save_manifest(db, record):
    key, universe, name, version, doc, sha, text, lengths, parts = record
    old = db.execute("SELECT hash,lengths FROM originals WHERE id=?", (key,)).fetchone()
    if old and tuple(old) != (sha, lengths):
        raise ValueError("Changed document or chunk layout requires a new version")
    if not old:
        existing = db.execute(
            "SELECT chunk,body FROM documents WHERE universe=? AND doc=?", (universe, doc)
        ).fetchall()
        expected = {str(i): p for i, p in enumerate(parts)}
        if any(expected.get(c) != b for c, b in existing):
            raise ValueError("Existing chunks differ from supplied document")
        db.execute(
            "INSERT INTO originals VALUES(?,?,?,?,?,?,?,?)",
            (key, universe, name, version, doc, sha, text, lengths),
        )


def manifest(store, text, name, universe, version, parts):
    record = prepare_manifest(text, name, universe, version, parts)
    with store.write() as db:
        save_manifest(db, record)
    return record.key, record.doc


def evidence(store, node_id, limit=5, offset=0):
    if node_id.startswith("S"):
        base = "SELECT id AS source,0 AS start,length(body) AS end,'document' AS kind FROM documents WHERE id=?"
    else:
        # Endorsements are whole-document provenance, not exact extraction quotes.
        # Keep them separate from the evidence table used by resolver/ranking queries.
        base = """SELECT source,start,end,kind FROM (
              SELECT obj,source,start,end,'quote' AS kind FROM evidence
              UNION ALL
              SELECT e.obj,e.source,0,length(d.body),'endorsement' AS kind
              FROM endorsements e JOIN documents d ON d.id=e.source
          ) WHERE obj=?"""
    rows = store.rows(
        f"""SELECT d.id,d.doc,d.chunk,d.body,e.start,e.end,
              o.id,o.name,o.version,o.hash,l.pos,d.hash,e.kind
          FROM ({base}) e JOIN documents d ON d.id=e.source
          LEFT JOIN source_locations l ON l.source=d.id LEFT JOIN originals o ON o.id=l.original
          ORDER BY d.doc,l.pos,d.id,e.start,e.end LIMIT ? OFFSET ?""",
        node_id,
        limit,
        offset,
    )
    result = []
    for key, doc, chunk, body, a, b, oid, name, version, sha, pos, local_sha, kind in rows:
        if not 0 <= a < b <= len(body) or hashlib.sha256(body.encode()).hexdigest() != local_sha:
            raise ValueError("Corrupt source or evidence range")
        quote = body[a:b]
        result.append(
            dict(
                source=key,
                evidence_kind=kind,
                source_runs=[
                    r[0]
                    for r in store.rows(
                        "SELECT run FROM source_runs WHERE source=? ORDER BY rowid DESC LIMIT 10",
                        key,
                    )
                ],
                document=name or doc,
                version=version,
                chunk=chunk,
                original=oid,
                coordinates="document" if oid else "chunk",
                hash=sha or local_sha,
                start=(pos or 0) + a,
                end=(pos or 0) + b,
                quote=quote,
                quote_hash=hashlib.sha256(quote.encode()).hexdigest(),
            )
        )
    return result


def chunk_nav(store, source_id: str) -> str:
    """Return a compact prev/next chunk pointer when a document spans multiple chunks."""
    rows = store.rows(
        "SELECT d.universe, d.doc, l.original FROM documents d "
        "LEFT JOIN source_locations l ON l.source=d.id WHERE d.id=?",
        source_id,
    )
    if not rows:
        return ""
    universe, doc, original = rows[0]
    if original:
        siblings = store.rows(
            "SELECT d.id, d.chunk FROM source_locations l "
            "JOIN documents d ON d.id=l.source "
            "WHERE l.original=? ORDER BY l.pos, d.id",
            original,
        )
    else:
        siblings = store.rows(
            "SELECT id, chunk FROM documents WHERE universe=? AND doc=?",
            universe,
            doc,
        )
        siblings.sort(key=lambda r: (int(r[1]) if str(r[1]).isdigit() else 10**9, str(r[1])))
    if len(siblings) <= 1:
        return ""
    ids = [r[0] for r in siblings]
    if source_id not in ids:
        return ""
    idx = ids.index(source_id)
    parts = [f"chunk {idx + 1}/{len(ids)}"]
    if idx > 0:
        parts.append(f"prev={ids[idx - 1]}")
    if idx + 1 < len(ids):
        parts.append(f"next={ids[idx + 1]}")
    if original:
        parts.append("or scope='document'")
    return "[" + " | ".join(parts) + "]"


def render(store, node_id, scope, limit, offset, before, after, start):
    if scope not in ("quote", "context", "paragraph", "chunk", "document"):
        raise ValueError("Unknown source scope")
    before, after = [max(0, min(4000, int(x))) for x in (before, after)]
    start = max(0, int(start))
    docs = evidence(store, node_id, limit + 1, offset)
    frames = frames_for_sources(store, [item["source"] for item in docs[:limit]])
    lines = []
    for item in docs[:limit]:
        oid = item["original"]
        if oid and scope != "chunk":
            body = store.rows("SELECT body FROM originals WHERE id=?", oid)[0][0]
            if (
                hashlib.sha256(body.encode()).hexdigest() != item["hash"]
                or body[item["start"] : item["end"]] != item["quote"]
            ):
                raise ValueError("Source verification failed")
        else:
            body = store.rows("SELECT body FROM documents WHERE id=?", item["source"])[0][0]
        a, b = item["start"], item["end"]
        if scope == "context":
            a, b = max(0, a - before), min(len(body), b + after)
        elif scope == "paragraph":
            a = body.rfind("\n", 0, a) + 1
            end = body.find("\n", b)
            b = len(body) if end < 0 else end
        elif scope in ("document", "chunk"):
            a, b = 0, len(body)
        a = min(b, a + start)
        end = min(b, a + 4000)
        meta = {k: v for k, v in item.items() if k != "quote"}
        meta.update(
            view_coordinates="chunk" if scope == "chunk" else item["coordinates"],
            view_start=a,
            view_end=end,
        )
        if end < b:
            meta["next_start"] = start + end - a
        frame_tag = format_frame_tag(frames.get(item["source"]))
        if frame_tag:
            meta["frame"] = frame_tag
        header = f"[id:{item['source']}] " + json.dumps(meta, ensure_ascii=False) + "\n"
        record_span(
            item["source"],
            item["document"],
            item["chunk"],
            meta["view_coordinates"],
            a,
            body[a:end],
            sum(len(line) + 1 for line in lines) + len(header),
            item["version"],
        )
        text = body[a:end]
        if scope == "chunk":
            nav = chunk_nav(store, item["source"])
            if nav:
                text = f"{text}\n{nav}"
        elif scope == "document" and end < b:
            total_pages = (b + 3999) // 4000
            page_no = (a // 4000) + 1
            next_start = start + end - a
            text = (
                f"{text}\n[page {page_no}/{total_pages} | {end}/{b} chars | "
                f"next: read_source(node_id={item['source']!r}, scope='document', start={next_start})]"
            )
        lines.append(header + text)
    if len(docs) > limit:
        lines.append(f"[next offset={offset + limit}]")
    return "\n".join(lines) or "(none)"
