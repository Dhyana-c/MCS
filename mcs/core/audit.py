"""Optional local execution log, isolated per request. No transport headers or hidden reasoning."""

import json
import logging
import re
import sqlite3
import uuid
import zlib
from contextlib import closing, contextmanager
from contextvars import ContextVar

_current = ContextVar("mcs_run", default=None)


def run_id():
    run = _current.get()
    return run[0] if run else None


@contextmanager
def recording(path, kind):
    if _current.get():
        yield run_id()
        return
    key = uuid.uuid4().hex
    token = _current.set((key, path))
    try:
        emit("begin", kind=kind)
        yield key
    except Exception as exc:
        emit("failure", error=type(exc).__name__)
        raise
    finally:
        emit("end")
        _current.reset(token)


def emit(stage, **data):
    run = _current.get()
    if not run or not run[1]:
        return
    try:
        raw = json.dumps(data, ensure_ascii=False, default=str)
        raw = re.sub(r"(?i)(bearer\s+|sk-)[a-z0-9_.-]+", "[redacted]", raw)
        raw = re.sub(
            r'(?i)("(?:api_key|authorization|auth_token|password)"\s*:\s*)"[^"]*"',
            r'\1"[redacted]"',
            raw,
        )
        with closing(sqlite3.connect(run[1], timeout=1)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS spans(
                id INTEGER PRIMARY KEY,run TEXT,stage TEXT,data BLOB,created TEXT DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("CREATE INDEX IF NOT EXISTS spans_by_run ON spans(run,id)")
            db.execute(
                "INSERT INTO spans(run,stage,data) VALUES(?,?,?)",
                (run[0], stage, zlib.compress(raw.encode())),
            )
    except Exception as exc:
        logging.getLogger(__name__).warning("Trace write failed: %s", type(exc).__name__)


def replay(path, key):
    with closing(sqlite3.connect(path)) as db:
        for stage, blob, created in db.execute(
            "SELECT stage,data,created FROM spans WHERE run=? ORDER BY id", (key,)
        ):
            yield dict(stage=stage, created=created, data=json.loads(zlib.decompress(blob)))
