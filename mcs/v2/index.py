"""Versioned, rebuildable dense index. SQLite is authoritative for evidence."""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from dataclasses import dataclass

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


class Index:
    def __init__(self, store, encoder):
        self.store = store
        self.encoder = encoder
        self.blocked_until = 0
        self.cache = {}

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

    def refresh(self, batches=1):
        if not self.encoder:
            return 0
        model = self.encoder.fingerprint
        count = 0
        for _ in range(batches):
            jobs = self.store.rows("""SELECT j.*,coalesce(n.name||' '||n.content,e.content,d.body) AS text
                FROM vector_jobs j LEFT JOIN nodes n ON j.obj=n.id LEFT JOIN events e ON j.obj=e.id
                LEFT JOIN documents d ON j.obj=d.id LIMIT 16""")
            if not jobs:
                break
            vecs = self._encode([r["text"] for r in jobs])
            if vecs is None:
                break
            with self.store.write() as db:
                for r, v in zip(jobs, vecs, strict=True):
                    db.execute(
                        "INSERT OR REPLACE INTO vectors VALUES(?,?,?,?,?)",
                        (r["obj"], r["universe"], r["kind"], model, v.tobytes()),
                    )
                    db.execute("DELETE FROM vector_jobs WHERE obj=?", (r["obj"],))
                    self.cache.pop((r["universe"], r["kind"], model), None)
                    count += 1
        return count

    def rebuild(self):
        with self.store.write() as db:
            db.execute("INSERT OR IGNORE INTO vector_jobs SELECT id,universe,kind FROM nodes")
            db.execute("INSERT OR IGNORE INTO vector_jobs SELECT id,universe,'event' FROM events")
            db.execute(
                "INSERT OR IGNORE INTO vector_jobs SELECT id,universe,'chunk' FROM documents"
            )
        self.cache.clear()

    def candidates(self, texts, universe, kind, k):
        if not texts or not self.encoder:
            return [[] for _ in texts]
        key = (universe, kind, self.encoder.fingerprint)
        if key not in self.cache:
            rows = self.store.rows(
                "SELECT obj,vec FROM vectors WHERE universe=? AND kind=? AND model=?", *key
            )
            if not rows:
                return [[] for _ in texts]
            try:
                import numpy as np
            except ImportError:
                return [[] for _ in texts]
            matrix = np.frombuffer(b"".join(r["vec"] for r in rows), dtype="<f4").reshape(
                len(rows), self.encoder.dim
            )
            self.cache[key] = ([r["obj"] for r in rows], matrix)
        ids, matrix = self.cache[key]
        output = []
        for begin in range(0, len(texts), 16):
            batch = texts[begin : begin + 16]
            vectors = self._encode(batch)
            if vectors is None:
                output.extend([] for _ in batch)
                continue
            for scores in vectors @ matrix.T:
                output.append([(ids[i], float(scores[i])) for i in (-scores).argsort()[:k]])
        return output
