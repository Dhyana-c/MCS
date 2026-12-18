"""Immutable document versions and source coordinates. Offsets count Python characters."""

import hashlib
import json

from mcs.stores.graph_store import digest


def manifest(store, text, name, universe, version, parts):
    sha = hashlib.sha256(text.encode()).hexdigest()
    name = name or sha
    version = version or ""
    key = digest(universe, name, version)
    doc = name if not version else f"{name}#mcs-version={key}"
    lengths = json.dumps([len(p) for p in parts])
    with store.write() as db:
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
    return key, doc


def evidence(store, node_id, limit=5, offset=0):
    if node_id.startswith("S"):
        base = "SELECT id AS source,0 AS start,length(body) AS end FROM documents WHERE id=?"
    else:
        base = "SELECT source,start,end FROM evidence WHERE obj=?"
    rows = store.rows(
        f"""SELECT d.id,d.doc,d.chunk,d.body,e.start,e.end,
              o.id,o.name,o.version,o.hash,l.pos,d.hash
          FROM ({base}) e JOIN documents d ON d.id=e.source
          LEFT JOIN source_locations l ON l.source=d.id LEFT JOIN originals o ON o.id=l.original
          ORDER BY d.doc,l.pos,d.id,e.start,e.end LIMIT ? OFFSET ?""",
        node_id,
        limit,
        offset,
    )
    result = []
    for key, doc, chunk, body, a, b, oid, name, version, sha, pos, local_sha in rows:
        if not 0 <= a < b <= len(body) or hashlib.sha256(body.encode()).hexdigest() != local_sha:
            raise ValueError("Corrupt source or evidence range")
        quote = body[a:b]
        result.append(
            dict(
                source=key,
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


def render(store, node_id, scope, limit, offset, before, after, start):
    if scope not in ("quote", "context", "paragraph", "chunk", "document"):
        raise ValueError("Unknown source scope")
    before, after = [max(0, min(4000, int(x))) for x in (before, after)]
    start = max(0, int(start))
    docs = evidence(store, node_id, limit + 1, offset)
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
        lines.append(
            f"[id:{item['source']}] " + json.dumps(meta, ensure_ascii=False) + "\n" + body[a:end]
        )
    if len(docs) > limit:
        lines.append(f"[next offset={offset + limit}]")
    return "\n".join(lines) or "(无)"
