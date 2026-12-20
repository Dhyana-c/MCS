"""Transactional physical partitions of one-hop views, independent of semantic edges."""

import json

from .request_budget import TooLarge


def line_bytes(line):
    # The agent embeds the view in JSON, then sends that JSON as message text.
    encoded = json.dumps(line, ensure_ascii=False)[1:-1]
    return len(json.dumps(encoded, ensure_ascii=False).encode()) - 2


def partition(rows, limit, *, allow_oversize=False):
    """Repeat the center, keep whole rows. Never create a new semantic identity."""
    center, *neighbors = rows
    base = line_bytes(center[1])
    if base > limit and not allow_oversize:
        raise TooLarge(f"Indivisible center exceeds neighborhood budget: {center[0]}")
    size = base
    page = 1
    for key, line in neighbors:
        cost = line_bytes(line) + 3  # double-escaped newline
        if base + cost > limit and not allow_oversize:
            raise TooLarge(f"Indivisible neighbor exceeds neighborhood budget: {center[0]} / {key}")
        if size > base and size + cost > limit:
            page += 1
            size = base
        size += cost
        yield key, page


def install(store, flush):
    """Track only local changes, including cuts, undo, and newly ambiguous names."""
    store.db.executescript("""
        CREATE TABLE IF NOT EXISTS neighborhood_pages(
            src TEXT, dst TEXT, page INTEGER NOT NULL, PRIMARY KEY(src,dst)
        ) WITHOUT ROWID;
        CREATE TEMP TABLE dirty_centers(id TEXT PRIMARY KEY) WITHOUT ROWID;
        CREATE TEMP TABLE dirty_labels(id TEXT PRIMARY KEY) WITHOUT ROWID;
        CREATE TEMP TRIGGER center_added AFTER INSERT ON nodes BEGIN
            INSERT OR IGNORE INTO dirty_centers VALUES(NEW.id);
        END;
        CREATE TEMP TRIGGER center_deleted AFTER DELETE ON nodes BEGIN
            DELETE FROM neighborhood_pages WHERE src=OLD.id;
        END;
        CREATE TEMP TRIGGER label_changed AFTER UPDATE OF name,content ON nodes BEGIN
            INSERT OR IGNORE INTO dirty_labels VALUES(NEW.id);
        END;
        CREATE TEMP TRIGGER arc_added AFTER INSERT ON adjacency BEGIN
            INSERT OR IGNORE INTO dirty_centers VALUES(NEW.src);
        END;
        CREATE TEMP TRIGGER arc_deleted AFTER DELETE ON adjacency BEGIN
            INSERT OR IGNORE INTO dirty_centers VALUES(OLD.src);
        END;
        CREATE TEMP TRIGGER ambiguity_added AFTER INSERT ON aliases
        WHEN EXISTS (SELECT 1 FROM aliases WHERE universe=NEW.universe AND name=NEW.name
                     AND entity<>NEW.entity) BEGIN
            INSERT OR IGNORE INTO dirty_labels SELECT entity FROM aliases
            WHERE universe=NEW.universe AND name=NEW.name;
        END;
        CREATE TEMP TRIGGER ambiguity_removed BEFORE DELETE ON aliases BEGIN
            INSERT OR IGNORE INTO dirty_labels SELECT entity FROM aliases
            WHERE universe=OLD.universe AND name=OLD.name;
        END;
    """)
    store.before_commit = flush


def changed(db):
    # A disambiguation suffix also appears on incident facts, even after directional cuts.
    if db.execute("SELECT 1 FROM dirty_labels LIMIT 1").fetchone():
        db.execute("""INSERT OR IGNORE INTO dirty_labels
            SELECT f.fact FROM dirty_labels d CROSS JOIN fact_entities f ON f.entity=d.id""")
        db.execute("INSERT OR IGNORE INTO dirty_centers SELECT id FROM dirty_labels")
        db.execute("""INSERT OR IGNORE INTO dirty_centers
            SELECT a.src FROM dirty_labels d CROSS JOIN adjacency a ON a.dst=d.id""")
        db.execute("DELETE FROM dirty_labels")
    for (key,) in db.execute("""SELECT d.id FROM dirty_centers d
                              CROSS JOIN nodes n ON n.id=d.id"""):
        yield key
    db.execute("DELETE FROM dirty_centers")
