"""SQLite-backed semantic incidence, directed navigation and separate event data."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import unicodedata
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from mcs.core.errors import MemoryShuttingDown

APP_ID = 0x4D435332
REALITY = "__reality__"

SCHEMA = """
CREATE TABLE nodes(
 id TEXT PRIMARY KEY, universe TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('entity','fact')),
 name TEXT NOT NULL, content TEXT NOT NULL, signature TEXT NOT NULL,
 UNIQUE(universe,kind,signature));
CREATE INDEX by_universe ON nodes(universe,kind);
CREATE TABLE aliases(universe TEXT, name TEXT, entity TEXT REFERENCES nodes,
 PRIMARY KEY(universe,name,entity));
CREATE TABLE fact_entities(fact TEXT REFERENCES nodes, entity TEXT REFERENCES nodes,
 PRIMARY KEY(fact,entity));
CREATE INDEX incident ON fact_entities(entity,fact);
CREATE TRIGGER valid_incidence BEFORE INSERT ON fact_entities
 WHEN NOT EXISTS (SELECT 1 FROM nodes f JOIN nodes e ON f.universe=e.universe
 WHERE f.id=NEW.fact AND e.id=NEW.entity AND f.kind='fact' AND e.kind='entity')
 BEGIN SELECT RAISE(ABORT,'invalid entity/fact pair'); END;
CREATE TABLE adjacency(src TEXT REFERENCES nodes, dst TEXT REFERENCES nodes, PRIMARY KEY(src,dst));
CREATE INDEX incoming ON adjacency(dst,src);
CREATE TRIGGER valid_arc BEFORE INSERT ON adjacency
 WHEN NOT EXISTS (SELECT 1 FROM fact_entities WHERE
 (fact=NEW.src AND entity=NEW.dst) OR (fact=NEW.dst AND entity=NEW.src))
 BEGIN SELECT RAISE(ABORT,'unknown incidence'); END;
CREATE TABLE documents(id TEXT PRIMARY KEY, universe TEXT, doc TEXT, chunk TEXT,
 hash TEXT, body TEXT, recorded TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(universe,doc,chunk));
CREATE TABLE evidence(obj TEXT, source TEXT REFERENCES documents, start INTEGER, end INTEGER,
 PRIMARY KEY(obj,source,start,end));
CREATE INDEX by_document ON evidence(source,obj);
CREATE TABLE pending(source TEXT REFERENCES documents, raw TEXT, reason TEXT);
CREATE TABLE events(id TEXT PRIMARY KEY, universe TEXT, content TEXT, clock TEXT,
 start TEXT, end TEXT, raw TEXT, precision TEXT, anchor TEXT, recorded TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX chronological ON events(universe,clock,start,id);
CREATE TRIGGER immutable_event BEFORE UPDATE ON events
 BEGIN SELECT RAISE(ABORT,'events are immutable'); END;
CREATE TABLE event_refs(event TEXT REFERENCES events, obj TEXT REFERENCES nodes, PRIMARY KEY(event,obj));
CREATE INDEX ref_events ON event_refs(obj,event);
CREATE TABLE cuts(src TEXT, dst TEXT, path TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(src,dst));
CREATE TABLE dependencies(a TEXT,b TEXT,src TEXT,dst TEXT,PRIMARY KEY(a,b,src,dst),
 FOREIGN KEY(src,dst) REFERENCES cuts ON DELETE CASCADE);
CREATE TABLE vector_jobs(obj TEXT PRIMARY KEY, universe TEXT, kind TEXT);
CREATE TABLE vectors(obj TEXT PRIMARY KEY, universe TEXT, kind TEXT, model TEXT, vec BLOB);
CREATE INDEX by_model ON vectors(model,universe,kind);
"""


# A node has a single queue entry for both vector views. Edges affect only their
# source, while editing a node also invalidates the views that refer to it.
VECTOR_TRIGGERS = (
    """
CREATE TRIGGER IF NOT EXISTS vector_node AFTER INSERT ON nodes BEGIN
 INSERT OR IGNORE INTO vector_jobs VALUES(NEW.id, NEW.universe, NEW.kind);
END;""",
    """
CREATE TRIGGER IF NOT EXISTS vector_added AFTER INSERT ON adjacency BEGIN
 INSERT OR IGNORE INTO vector_jobs SELECT id,universe,kind FROM nodes WHERE id=NEW.src;
END;""",
    """
CREATE TRIGGER IF NOT EXISTS vector_removed AFTER DELETE ON adjacency BEGIN
 INSERT OR IGNORE INTO vector_jobs SELECT id,universe,kind FROM nodes WHERE id=OLD.src;
END;""",
    """
CREATE TRIGGER IF NOT EXISTS vector_content AFTER UPDATE OF name,content ON nodes BEGIN
 INSERT OR IGNORE INTO vector_jobs SELECT id,universe,kind FROM nodes
 WHERE id IN (SELECT src FROM adjacency WHERE dst=NEW.id);
 DELETE FROM vectors WHERE obj=NEW.id;
 INSERT OR IGNORE INTO vector_jobs VALUES(NEW.id, NEW.universe, NEW.kind);
END;""",
)


def storage_layout(path):
    """Inspect without creating files or modifying an existing plugin store."""
    if (
        not path
        or str(path) == ":memory:"
        or not Path(path).is_file()
        or not Path(path).stat().st_size
    ):
        return None
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if db.execute("PRAGMA application_id").fetchone()[0] == APP_ID:
            return "graph"
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables:
            return None
        if {"nodes", "edges"} <= tables and "node_class" in {
            r[1] for r in db.execute("PRAGMA table_info(nodes)")
        }:
            return "plugin"
        raise ValueError("Unrecognized SQLite schema, refusing to modify database")
    finally:
        db.close()


def norm(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def uid(prefix):
    return prefix + uuid.uuid4().hex


@dataclass(frozen=True)
class Cut:
    src: str
    dst: str
    path: tuple[str, ...]


class Store:
    def __init__(self, path, *, readonly=False):
        self.before_commit = None
        self.lock = threading.RLock()
        # Citation counters do not change vector contents or membership.
        self.activation_changes = 0
        self._closed = False
        self.readonly = bool(readonly)
        if self.readonly:
            if not path or str(path) == ":memory:":
                raise ValueError("Cannot open :memory: in read-only mode")
            db_path = Path(path)
            if not db_path.is_file():
                raise FileNotFoundError(f"Database file not found: {path}")
            uri = db_path.resolve().as_uri() + "?mode=ro"
            self.db = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=10)
            self.db.row_factory = sqlite3.Row
            try:
                self.db.execute("PRAGMA query_only=ON")
                app = self.db.execute("PRAGMA application_id").fetchone()[0]
                ver = self.db.execute("PRAGMA user_version").fetchone()[0]
                if app != APP_ID or ver != 1:
                    raise ValueError(
                        "Expected a native MCS graph database; migrate legacy stores explicitly"
                    )
            except Exception:
                self.db.close()
                raise
            return
        if path and str(path) != ":memory:":
            # Pin a relative path to the working directory at open time, so a later
            # change of directory cannot redirect the same database elsewhere.
            path = str(Path(path).expanduser().resolve())
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            app = self.db.execute("PRAGMA application_id").fetchone()[0]
            if not app and not self.db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                self.db.executescript(
                    f"BEGIN IMMEDIATE; PRAGMA application_id={APP_ID}; PRAGMA user_version=1;"
                    + SCHEMA
                    + "COMMIT;"
                )
            elif app != APP_ID or self.db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError(
                    "Expected a native MCS graph database; migrate legacy stores explicitly"
                )
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS memory_activation(
                    obj TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
                    strength REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS originals(
                    id TEXT PRIMARY KEY, universe TEXT, name TEXT, version TEXT, doc TEXT,
                    hash TEXT, body TEXT, lengths TEXT, UNIQUE(universe,doc));
                CREATE TABLE IF NOT EXISTS source_locations(
                    source TEXT PRIMARY KEY REFERENCES documents, original TEXT REFERENCES originals, pos INTEGER);
                CREATE TABLE IF NOT EXISTS source_runs(
                    source TEXT REFERENCES documents, run TEXT, PRIMARY KEY(source,run));
                CREATE TABLE IF NOT EXISTS endorsements(
                    obj TEXT, source TEXT REFERENCES documents, PRIMARY KEY(obj,source));
                CREATE INDEX IF NOT EXISTS endorsement_by_document ON endorsements(source,obj);
                CREATE TABLE IF NOT EXISTS revisions(
                    id TEXT PRIMARY KEY, target TEXT, operation TEXT, proposal TEXT, fingerprint TEXT,
                    status TEXT, review TEXT, journal TEXT, run_id TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS revision_objects(revision TEXT REFERENCES revisions,obj TEXT,PRIMARY KEY(revision,obj));
                CREATE INDEX IF NOT EXISTS revision_by_object ON revision_objects(obj);
                CREATE INDEX IF NOT EXISTS revision_target ON revisions(target);
                CREATE TABLE IF NOT EXISTS redirects(old TEXT PRIMARY KEY, current TEXT);
                CREATE TABLE IF NOT EXISTS summaries(
                    id TEXT PRIMARY KEY,
                    universe TEXT NOT NULL,
                    center TEXT REFERENCES nodes(id) ON DELETE CASCADE,
                    scope TEXT NOT NULL DEFAULT 'hub',
                    level INTEGER NOT NULL DEFAULT 2,
                    label TEXT NOT NULL,
                    content TEXT NOT NULL,
                    covers_json TEXT,
                    model_fp TEXT,
                    dirty INTEGER NOT NULL DEFAULT 0,
                    updated TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS summaries_by_center ON summaries(center);
                CREATE TABLE IF NOT EXISTS summary_members(
                    summary TEXT NOT NULL REFERENCES summaries(id) ON DELETE CASCADE,
                    member TEXT NOT NULL,
                    PRIMARY KEY(summary, member)
                );
                CREATE TABLE IF NOT EXISTS chunk_frames(
                    source TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
                    universe TEXT NOT NULL,
                    doc TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    time_value TEXT,
                    time_mode TEXT NOT NULL DEFAULT 'unknown',
                    time_source TEXT,
                    place_value TEXT,
                    place_mode TEXT NOT NULL DEFAULT 'unknown',
                    place_source TEXT,
                    place_ttl INTEGER NOT NULL DEFAULT 0,
                    depth INTEGER NOT NULL DEFAULT 0,
                    parent_source TEXT,
                    updated TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS chunk_frames_by_doc ON chunk_frames(universe, doc, seq);
                CREATE TABLE IF NOT EXISTS source_docs(
                    doc_key TEXT PRIMARY KEY,
                    universe TEXT NOT NULL,
                    doc TEXT NOT NULL,
                    original TEXT,
                    doc_seq INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    char_len INTEGER NOT NULL,
                    seg_count INTEGER NOT NULL,
                    session_time TEXT,
                    time_mode TEXT NOT NULL DEFAULT 'unknown',
                    time_source TEXT,
                    updated TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS source_docs_by_universe ON source_docs(universe, doc_seq);
                CREATE TABLE IF NOT EXISTS source_segments(
                    id TEXT PRIMARY KEY,
                    universe TEXT NOT NULL,
                    doc_key TEXT NOT NULL REFERENCES source_docs(doc_key) ON DELETE CASCADE,
                    doc TEXT NOT NULL,
                    original TEXT,
                    doc_seq INTEGER NOT NULL,
                    seg_seq INTEGER NOT NULL,
                    speaker TEXT,
                    turn_id INTEGER,
                    char_start INTEGER NOT NULL,
                    char_end INTEGER NOT NULL,
                    first_source TEXT,
                    sources_json TEXT NOT NULL,
                    session_time TEXT,
                    time_mode TEXT NOT NULL DEFAULT 'unknown',
                    preview TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS source_segments_by_order ON source_segments(universe, doc_seq, seg_seq);
                CREATE INDEX IF NOT EXISTS source_segments_by_doc ON source_segments(universe, doc, seg_seq);
                CREATE VIEW IF NOT EXISTS active_events AS
                    SELECT * FROM events WHERE id NOT IN (SELECT old FROM redirects);
            """)
            # Only source-only documents need a marker. Upgrade known historical
            # endorsements once without reclassifying successful empty extractions on reopen.
            with self.write() as db:
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='unextracted'"
                ).fetchone():
                    db.execute(
                        "CREATE TABLE unextracted(source TEXT PRIMARY KEY REFERENCES documents ON DELETE CASCADE)"
                    )
                    db.execute("""INSERT INTO unextracted
                        SELECT DISTINCT source FROM endorsements EXCEPT SELECT source FROM evidence""")
            self.db.execute("CREATE INDEX IF NOT EXISTS aliases_by_entity ON aliases(entity)")
            summary_cols = {
                r[1]: r for r in self.db.execute("PRAGMA table_info(summaries)")
            }
            if summary_cols and ("scope" not in summary_cols or summary_cols["center"][3] == 1):
                # Toggle foreign_keys outside the transaction and rebuild summary_members
                # alongside summaries so SQLite never rewrites FKs to a dropped temp table.
                self.db.execute("PRAGMA foreign_keys=OFF")
                try:
                    with self.write() as db:
                        old_summaries = [
                            tuple(r)
                            for r in db.execute(
                                "SELECT id, universe, center, level, label, content, dirty, updated "
                                "FROM summaries"
                            )
                        ]
                        old_members = [
                            tuple(r)
                            for r in db.execute("SELECT summary, member FROM summary_members")
                        ]
                        db.execute("DROP TABLE summary_members")
                        db.execute("DROP TABLE summaries")
                        db.execute("""
                            CREATE TABLE summaries(
                                id TEXT PRIMARY KEY,
                                universe TEXT NOT NULL,
                                center TEXT REFERENCES nodes(id) ON DELETE CASCADE,
                                scope TEXT NOT NULL DEFAULT 'hub',
                                level INTEGER NOT NULL DEFAULT 2,
                                label TEXT NOT NULL,
                                content TEXT NOT NULL,
                                covers_json TEXT,
                                model_fp TEXT,
                                dirty INTEGER NOT NULL DEFAULT 0,
                                updated TEXT DEFAULT CURRENT_TIMESTAMP
                            )
                        """)
                        db.execute(
                            "CREATE INDEX IF NOT EXISTS summaries_by_center ON summaries(center)"
                        )
                        db.execute(
                            "CREATE INDEX IF NOT EXISTS summaries_by_scope "
                            "ON summaries(universe, scope)"
                        )
                        db.execute("""
                            CREATE TABLE summary_members(
                                summary TEXT NOT NULL REFERENCES summaries(id) ON DELETE CASCADE,
                                member TEXT NOT NULL,
                                PRIMARY KEY(summary, member)
                            )
                        """)
                        db.executemany(
                            """INSERT INTO summaries(
                                   id, universe, center, scope, level, label, content,
                                   covers_json, model_fp, dirty, updated
                               ) VALUES(?,?,?,'hub',?,?,?,NULL,NULL,?,?)""",
                            old_summaries,
                        )
                        db.executemany(
                            "INSERT INTO summary_members(summary, member) VALUES(?,?)",
                            old_members,
                        )
                finally:
                    self.db.execute("PRAGMA foreign_keys=ON")
            elif summary_cols:
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS summaries_by_scope ON summaries(universe, scope)"
                )
            if "hop" not in {r[1] for r in self.db.execute("PRAGMA table_info(vectors)")}:
                with self.write() as db:
                    if "hop" not in {r[1] for r in db.execute("PRAGMA table_info(vectors)")}:
                        db.execute("ALTER TABLE vectors ADD COLUMN hop BLOB")
                        db.execute("ALTER TABLE vectors ADD COLUMN hop_hash TEXT")
                        db.execute("ALTER TABLE vectors ADD COLUMN hop_bytes INTEGER")
                        db.execute(
                            "INSERT OR IGNORE INTO vector_jobs SELECT id,universe,kind FROM nodes"
                        )
                        for trigger in VECTOR_TRIGGERS:
                            db.execute(trigger)
        except Exception:
            self.db.close()
            raise

    def has_table(self, name):
        return bool(
            self.rows("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", name)
        )

    @contextmanager
    def write(self):
        with self.lock:
            if self._closed:
                raise MemoryShuttingDown("Memory graph is shutting down")
            if self.readonly:
                raise PermissionError("Database is opened in read-only mode")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                yield self.db
                if self.before_commit is not None:
                    self.before_commit(self.db)

    def rows(self, sql, *params):
        with self.lock:
            if self._closed:
                raise MemoryShuttingDown("Memory graph is shutting down")
            return list(self.db.execute(sql, params))

    def close(self):
        with self.lock:
            if not self._closed:
                self._closed = True
                self.db.close()

    def node(self, key):
        rows = self.rows("SELECT * FROM nodes WHERE id=?", key)
        if not rows:
            raise KeyError(key)
        return rows[0]

    def entity(self, universe, name, description, identity, aliases=()):
        sig = digest(identity)
        self.db.execute(
            "INSERT OR IGNORE INTO nodes VALUES(?,?,'entity',?,?,?)",
            (uid("E"), universe, name, description, sig),
        )
        key = self.rows(
            "SELECT id FROM nodes WHERE universe=? AND kind='entity' AND signature=?", universe, sig
        )[0][0]
        self.aliases(universe, key, [name, *aliases])
        return key

    def aliases(self, universe, key, names):
        entity = self.node(key)
        if entity["universe"] != universe or entity["kind"] != "entity":
            raise ValueError("Invalid alias target")
        self.db.executemany(
            "INSERT OR IGNORE INTO aliases VALUES(?,?,?)",
            [(universe, norm(n), key) for n in names if n.strip()],
        )

    def fact(self, universe, content, refs):
        refs = sorted(set(refs))
        if not refs:
            raise ValueError("At least one entity required")
        sig = digest(content.strip(), refs)
        found = self.rows(
            "SELECT id FROM nodes WHERE universe=? AND kind='fact' AND signature=?", universe, sig
        )
        if found:
            return found[0][0]  # Never re-open a cut on replay.
        key = uid("F")
        self.db.execute(
            "INSERT INTO nodes VALUES(?,?,'fact','',?,?)", (key, universe, content, sig)
        )
        for entity in refs:
            self.db.execute("INSERT INTO fact_entities VALUES(?,?)", (key, entity))
            self.db.executemany("INSERT INTO adjacency VALUES(?,?)", [(entity, key), (key, entity)])
        return key

    def event(self, universe, text, refs, clock, start, end, raw, precision, anchor):
        if start and end and end <= start:
            raise ValueError("Invalid half-open interval")
        if any(self.node(k)["universe"] != universe for k in refs):
            raise ValueError("Cross-universe event")
        key = uid("T")
        self.db.execute(
            "INSERT INTO events(id,universe,content,clock,start,end,raw,precision,anchor) VALUES(?,?,?,?,?,?,?,?,?)",
            (key, universe, text, clock, start, end, raw, precision, anchor),
        )
        self.db.executemany("INSERT INTO event_refs VALUES(?,?)", [(key, k) for k in set(refs)])
        return key

    def sample_events(self, entity_id, limit=5):
        """Sample IDs without replacement, then fetch only the selected full events."""
        entity = self.node(entity_id)
        if entity["kind"] != "entity":
            raise ValueError("Expected an entity ID")
        return self.rows(
            """SELECT e.* FROM (
                 SELECT event FROM event_refs WHERE obj=? AND event NOT IN (SELECT old FROM redirects) ORDER BY random() LIMIT ?
               ) sample JOIN events e ON e.id=sample.event
               WHERE e.universe=?""",
            entity_id,
            max(1, min(100, int(limit))),
            entity["universe"],
        )

    def timeline(
        self,
        universe,
        refs=(),
        start=None,
        end=None,
        clock="calendar",
        limit=20,
        offset=0,
        reverse=False,
    ):
        sql = "SELECT * FROM active_events WHERE universe=? AND clock=?"
        params = [universe, clock]
        for key in set(refs):
            sql += " AND id IN (SELECT event FROM event_refs WHERE obj=?)"
            params.append(key)
        if start:
            sql += " AND end>?"
            params.append(start)
        if end:
            sql += " AND start<?"
            params.append(end)
        order = "DESC" if reverse else "ASC"
        sql += f" ORDER BY start IS NULL, start {order},id {order} LIMIT ? OFFSET ?"
        return self.rows(sql, *params, limit, offset)

    def outgoing(self, node, limit=60, offset=0, complete=False):
        if complete:
            base = (
                "SELECT entity AS dst FROM fact_entities WHERE fact=? UNION ALL "
                "SELECT fact AS dst FROM fact_entities WHERE entity=?"
            )
            params = (node, node)
        else:
            base = "SELECT dst FROM adjacency WHERE src=?"
            params = (node,)
        return self.rows(
            "SELECT n.* FROM ("
            + base
            + ") a JOIN nodes n ON n.id=a.dst ORDER BY a.dst LIMIT ? OFFSET ?",
            *params,
            limit,
            offset,
        )

    def path(self, src, dst, hops=6, skip=None, max_visits=3000):
        queue = deque([(src,)])
        visited = {src}
        while queue:
            path = queue.popleft()
            if path[-1] == dst:
                return path
            if len(path) > hops:
                continue
            for row in self.rows(
                "SELECT dst FROM adjacency WHERE src=? ORDER BY dst LIMIT ?", path[-1], max_visits
            ):
                key = row[0]
                if key in visited or (path[-1], key) == skip:
                    continue
                if len(visited) >= max_visits:
                    return None
                visited.add(key)
                queue.append((*path, key))
        return None

    def apply_cuts(self, plans):
        """Validate the entire batch, including dependencies of earlier reductions."""
        plans = list(plans)
        with self.write() as db:
            for plan in plans:
                a, b = plan.src, plan.dst
                if db.execute("SELECT 1 FROM dependencies WHERE a=? AND b=?", (a, b)).fetchone():
                    raise ValueError("Prior path depends on this arc")
                if not db.execute(
                    "SELECT 1 FROM adjacency WHERE src=? AND dst=?", (b, a)
                ).fetchone():
                    raise ValueError("Preserve reverse direction")
                if db.execute("DELETE FROM adjacency WHERE src=? AND dst=?", (a, b)).rowcount != 1:
                    raise ValueError("Stale plan")
            for p in plans:
                path = p.path
                if (
                    not 4 <= len(path) <= 6
                    or len(set(path)) != len(path)
                    or path[0] != p.src
                    or path[-1] != p.dst
                ):
                    raise ValueError("Invalid witness")
                db.execute(
                    "INSERT INTO cuts(src,dst,path) VALUES(?,?,?)", (p.src, p.dst, json.dumps(path))
                )
                for a, b in zip(path, path[1:], strict=False):
                    if not db.execute(
                        "SELECT 1 FROM adjacency WHERE src=? AND dst=?", (a, b)
                    ).fetchone():
                        raise ValueError("Broken witness")
                    db.execute("INSERT INTO dependencies VALUES(?,?,?,?)", (a, b, p.src, p.dst))

    def undo(self, src):
        with self.write() as db:
            db.execute("INSERT INTO adjacency SELECT src,dst FROM cuts WHERE src=?", (src,))
            return db.execute("DELETE FROM cuts WHERE src=?", (src,)).rowcount
