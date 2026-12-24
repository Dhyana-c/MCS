"""Versioned, rebuildable dense index. SQLite is authoritative for evidence."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass

from mcs.stores.graph_store import digest

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Embedding:
    url: str = "http://127.0.0.1:11345/v1/embeddings"
    model: str = "bge-m3"
    version: str = "int8-v1"
    dim: int = 1024
    timeout: float = 5.0

    @property
    def fingerprint(self):
        return f"{self.model}:{self.version}:{self.dim}"

    def encode(self, texts):
        import numpy as np

        body = json.dumps(dict(model=self.model, input=texts)).encode()
        request = urllib.request.Request(self.url, body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout) as r:
            data = json.load(r)
        if data.get("model") != self.model:
            raise ValueError("Embedding model mismatch")
        rows = sorted(data["data"], key=lambda v: v["index"])
        if [r["index"] for r in rows] != list(range(len(texts))):
            raise ValueError("Embedding result order mismatch")
        matrix = np.asarray([r["embedding"] for r in rows], dtype="<f4")
        if matrix.shape != (len(texts), self.dim) or not np.isfinite(matrix).all():
            raise ValueError("Invalid embedding shape or values")
        lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
        if not np.all(lengths > 0):
            raise ValueError("Empty embedding")
        return matrix / lengths


def resolve_embedding(value):
    """Leave explicit encoder instances and disabled graphs untouched."""
    if not isinstance(value, str):
        return value
    from .local_embedding import LocalEmbedding, installed

    url = os.getenv("MCS_EMBEDDING_URL")
    if value == "auto":
        value = "http" if url else ("local" if installed() else "off")
    if value == "http":
        return Embedding(url=url or Embedding.url)
    if value == "local":
        return LocalEmbedding()
    if value == "off":
        return None
    raise ValueError("Expected embedding mode auto, local, http or off")


def configured_embedding(*, vectors=False, mode=None):
    return resolve_embedding(mode or ("http" if vectors else os.getenv("MCS_EMBEDDING", "off")))


class Index:
    def __init__(self, store, encoder):
        self.store = store
        self.encoder = encoder
        if self.has_incompatible_vectors():
            logger.warning(
                "Different embedding versions in this graph. Only matching vectors are used. "
                "Run mcs reindex with the selected backend for full coverage."
            )
        self.blocked_until = 0
        self.cache = {}
        self._load_lock = threading.Lock()
        self.query_cache = OrderedDict()
        self.revision = None
        self.hop_bytes = 8000

    def has_incompatible_vectors(self):
        # Two index ranges, including vectors invalidated during a rebuild.
        return self.encoder is not None and bool(
            self.store.rows(
                "SELECT 1 FROM vectors WHERE model<?1 OR model>?1 LIMIT 1",
                self.encoder.fingerprint,
            )
        )

    def _sync(self):
        with self.store.lock:
            revision = (
                self.store.db.total_changes - self.store.activation_changes,
                self.store.rows("PRAGMA data_version")[0][0],
            )
        if self.revision != revision:
            self.cache.clear()
            self.revision = revision

    def query_vectors(self, texts):
        if not self.encoder or not texts:
            return None
        model = self.encoder.fingerprint
        unique = list(dict.fromkeys(texts))
        result = {
            s: self.query_cache[(model, digest(s))]
            for s in unique
            if (model, digest(s)) in self.query_cache
        }
        missing = [s for s in unique if s not in result]
        if missing:
            values = self._encode(missing)
            if values is None:
                return None
            for text, vec in zip(missing, values, strict=True):
                result[text] = vec
                self.query_cache[(model, digest(text))] = vec.copy()
                if len(self.query_cache) > 128:
                    self.query_cache.popitem(last=False)
        return [result[s] for s in texts]

    def neighborhood(self, obj):
        center = self.store.node(obj)
        parts = [f"{center['kind']} {center['name']} {center['content']}"]
        # Independent of pagination, UUID generation and insertion order.
        for row in self.store.rows(
            """SELECT n.kind,n.name,n.content FROM adjacency a
                JOIN nodes n ON n.id=a.dst WHERE a.src=? ORDER BY n.kind,n.name,n.content""",
            obj,
        ):
            parts.append(f"{row[0]} {row[1]} {row[2]}")
        return "\n".join(parts)

    def order_neighbors(self, rows, goal, focus):
        """Rank only visible neighbors, before pagination. Never follow inbound arcs."""
        if not rows or not self.encoder or not goal:
            return rows
        vectors = self.query_vectors([goal, focus or goal])
        if vectors is None:
            return rows
        import numpy as np

        original, current = vectors
        weights = 0.4 * original + 0.6 * current
        scores = {}
        for i in range(0, len(rows), 500):
            ids = [r["id"] for r in rows[i : i + 500]]
            for key, blob in self.store.rows(
                "SELECT obj,vec FROM vectors WHERE model=? AND obj IN ("
                + ",".join("?" for _ in ids)
                + ")",
                self.encoder.fingerprint,
                *ids,
            ):
                scores[key] = float(np.frombuffer(blob, dtype="<f4") @ weights)
        return sorted(rows, key=lambda r: -scores.get(r["id"], -2))

    def _encode(self, texts):
        if not self.encoder or time.monotonic() < self.blocked_until:
            return None
        try:
            return self.encoder.encode(texts)
        except Exception as exc:
            self.blocked_until = time.monotonic() + 15
            logger.warning(
                "Embedding unavailable (%s), falling back to lexical search", type(exc).__name__
            )
            return None

    def prepare_centers(self, keys):
        """Prime V0 for bulk ingestion. Keep every job queued until full refresh."""
        if not self.encoder or not keys:
            return
        model = self.encoder.fingerprint
        keys = list(set(keys))
        for start in range(0, len(keys), 16):
            group = keys[start : start + 16]
            marks = ",".join("?" for _ in group)
            rows = self.store.rows(
                f"""SELECT n.id,n.universe,n.kind,n.name||' '||n.content AS text
                FROM nodes n LEFT JOIN vectors v ON n.id=v.obj AND v.model=?
                WHERE n.id IN ({marks}) AND v.obj IS NULL""",
                model,
                *group,
            )
            if not rows:
                continue
            vectors = self._encode([row["text"] for row in rows])
            if vectors is None:
                # Primary commits must not depend on embedding availability; leave jobs queued.
                return
            with self.store.write() as db:
                for row, v in zip(rows, vectors, strict=True):
                    db.execute(
                        """INSERT OR REPLACE INTO vectors(obj,universe,kind,model,vec)
                        SELECT id,universe,kind,?,? FROM nodes
                        WHERE id=? AND name||' '||content=? AND id IN (SELECT obj FROM vector_jobs WHERE obj=?)""",
                        (model, v.tobytes(), row["id"], row["text"], row["id"]),
                    )

    def refresh(self, batches=1, *, batch_size=16):
        """One job per object. Edges never cause a second encoding of an unchanged V0."""
        if not self.encoder:
            return 0
        model = self.encoder.fingerprint
        count = 0
        for _ in range(batches):
            jobs = self.store.rows(
                """SELECT j.*,coalesce(n.name||' '||n.content,e.content,d.body) AS text,
                v.vec,v.hop,v.hop_hash
                FROM vector_jobs j LEFT JOIN nodes n ON j.obj=n.id LEFT JOIN events e ON j.obj=e.id
                LEFT JOIN documents d ON j.obj=d.id LEFT JOIN vectors v ON v.obj=j.obj AND v.model=?
                ORDER BY j.rowid LIMIT ?""",
                model,
                batch_size,
            )
            if not jobs:
                break
            inputs = {}
            pending = []
            for job in jobs:
                obj = job["obj"]
                if job["vec"] is None:
                    inputs[obj, 0] = job["text"]
                view = signature = size = None
                if job["kind"] in ("entity", "fact"):
                    view = self.neighborhood(obj)
                    size = len(view.encode())
                    if size <= self.hop_bytes:
                        signature = digest("outgoing-v1", view)
                        if not job["hop"] or signature != job["hop_hash"]:
                            inputs[obj, 1] = view
                pending.append((job, view, signature, size))
            encoded = {}
            keys = (
                sorted(inputs, key=lambda k: len(inputs[k].encode()))
                if batch_size > 16
                else list(inputs)
            )
            for start in range(0, len(keys), 16):
                group = keys[start : start + 16]
                vectors = self._encode([inputs[k] for k in group])
                if vectors is None:
                    return count
                encoded.update((k, v.tobytes()) for k, v in zip(group, vectors, strict=True))
            with self.store.write() as db:
                for job, view, signature, size in pending:
                    obj = job["obj"]
                    # Recheck the snapshot after HTTP, without holding a DB lock during inference.
                    if (
                        view is not None
                        and not db.execute("SELECT 1 FROM nodes WHERE id=?", (obj,)).fetchone()
                    ):
                        continue
                    if view is not None and (
                        self.neighborhood(obj) != view
                        or db.execute(
                            "SELECT name||' '||content FROM nodes WHERE id=?", (obj,)
                        ).fetchone()[0]
                        != job["text"]
                    ):
                        continue
                    if not db.execute("DELETE FROM vector_jobs WHERE obj=?", (obj,)).rowcount:
                        continue
                    db.execute(
                        """INSERT OR REPLACE INTO vectors
                        (obj,universe,kind,model,vec,hop,hop_hash,hop_bytes) VALUES(?,?,?,?,?,?,?,?)""",
                        (
                            obj,
                            job["universe"],
                            job["kind"],
                            model,
                            encoded.get((obj, 0), job["vec"]),
                            encoded.get((obj, 1), job["hop"]) if signature else None,
                            signature,
                            size,
                        ),
                    )
                    count += 1
        return count

    def rebuild(self):
        with self.store.write() as db:
            db.execute("UPDATE vectors SET model='', hop_hash=NULL")
            db.execute("INSERT OR IGNORE INTO vector_jobs SELECT id,universe,kind FROM nodes")
            db.execute(
                "INSERT OR IGNORE INTO vector_jobs SELECT id,universe,'event' FROM active_events"
            )
            db.execute(
                "INSERT OR IGNORE INTO vector_jobs SELECT id,universe,'chunk' FROM documents"
            )
        self.cache.clear()

    @staticmethod
    def scores(matrix, hop, focus, original):
        base = matrix @ focus
        return base if hop is None else 0.2 * base + hop @ (0.5 * focus + 0.3 * original)

    def rank_views(self, views, query, goal, limit=12):
        """Score plugin-provided views without writing to plugin-owned tables."""
        vectors = self.query_vectors([query, goal or query])
        if vectors is None:
            return []
        focus, original = vectors
        ranked = []
        from itertools import islice

        import numpy as np

        views = iter(views)
        while batch := list(islice(views, 8)):
            texts = []
            for _, center, view in batch:
                texts.extend([center, view if len(view.encode()) <= self.hop_bytes else center])
            values = self.query_vectors(texts)
            if values is None:
                return []
            scores = self.scores(np.asarray(values[::2]), np.asarray(values[1::2]), focus, original)
            ranked.extend(
                (float(score), item[0]) for item, score in zip(batch, scores, strict=True)
            )
            ranked = sorted(ranked, reverse=True)[:limit]
        return [key for _, key in ranked]

    def candidates(self, texts, universe, kind, k, *, contextual=False, goal=None, min_score=None):
        """Ingestion always uses V0. Querying blends V1 with the center's own V0."""
        if not texts or not self.encoder:
            return [[] for _ in texts]
        with self._load_lock:
            self._sync()
            key = (universe, kind, self.encoder.fingerprint)
            entry = self._load_matrix(key)
        if entry is None:
            return [[] for _ in texts]
        ids, matrix, hop = entry
        return self._rank_candidates(texts, k, contextual, goal, key, ids, matrix, hop, min_score)

    def _load_matrix(self, key):
        if key not in self.cache:
            rows = self.store.rows(
                """SELECT v.obj,v.vec,
                CASE WHEN j.obj IS NULL THEN v.hop END FROM vectors v
                LEFT JOIN vector_jobs j ON j.obj=v.obj
                WHERE v.obj NOT IN (SELECT old FROM redirects) AND v.universe=? AND v.kind=? AND v.model=? ORDER BY v.obj""",
                *key,
            )
            if not rows:
                return None
            try:
                import numpy as np
            except ImportError:
                return None
            matrix = np.frombuffer(b"".join(r[1] for r in rows), dtype="<f4").reshape(
                len(rows), self.encoder.dim
            )
            hop = None
            if any(r[2] for r in rows):
                hop = np.frombuffer(b"".join(r[2] or r[1] for r in rows), dtype="<f4").reshape(
                    len(rows), self.encoder.dim
                )
            self.cache[key] = ([r[0] for r in rows], matrix, hop)
        return self.cache[key]

    def _rank_candidates(self, texts, k, contextual, goal, key, ids, matrix, hop, min_score=None):
        output = []
        for begin in range(0, len(texts), 16):
            batch = texts[begin : begin + 16]
            vectors = self.query_vectors(batch) if contextual else self._encode(batch)
            if vectors is None:
                output.extend([] for _ in batch)
                continue
            goal_vec = (
                self.query_vectors([goal]) if contextual and goal and hop is not None else None
            )
            # The encoder can yield to a concurrent writer. Never serve the
            # cached topology if it changed while waiting for the response.
            self._sync()
            if key not in self.cache:
                return [[] for _ in texts]
            for focus in vectors:
                original = goal_vec[0] if goal_vec is not None else focus
                scores = self.scores(matrix, hop if contextual else None, focus, original)
                order = (-scores).argsort()
                if min_score is not None:
                    order = order[scores[order] >= min_score]
                output.append([(ids[i], float(scores[i])) for i in order[:k]])
        return output
