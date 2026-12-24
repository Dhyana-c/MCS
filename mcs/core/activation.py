"""Decaying citation strength for ranking visible neighbors at read time."""

import time

from . import provenance

HALF_LIFE_SECONDS = 30 * 86400
HOT_THRESHOLD = 0.5


def _decay(strength, updated, now):
    return strength * 0.5 ** (max(0, now - updated) / HALF_LIFE_SECONDS)


def cited_nodes(store, observations):
    """Credit only evidence fully contained in a verified, cited passage."""
    keys = set()
    for obs in observations:
        target = obs.source_target
        if not target or not target.startswith(("E", "F", "S")):
            continue
        for span in obs.spans:
            if not provenance.verified_span(store, span):
                continue
            # Document pages can start far away from the requested quote.
            rows = store.rows(
                """SELECT DISTINCT e.obj FROM evidence e
                   LEFT JOIN source_locations l ON l.source=e.source
                   WHERE e.source=? AND (? IS NULL OR e.obj=?)
                   AND e.start >= ? - CASE WHEN ? THEN coalesce(l.pos,0) ELSE 0 END
                   AND e.end <= ? - CASE WHEN ? THEN coalesce(l.pos,0) ELSE 0 END
                   LIMIT 2""",
                span["source"],
                None if target.startswith("S") else target,
                target,
                span["start"],
                span["coordinates"] == "document",
                span["end"],
                span["coordinates"] == "document",
            )
            # A raw source citation cannot disambiguate multiple objects.
            if len(rows) == 1 and rows[0][0].startswith(("E", "F")):
                keys.add(rows[0][0])
    return keys


def reinforce(store, keys):
    """One increment per cited entity or fact per successful answer."""
    if store.readonly or not keys:
        return
    with store.write() as db:
        now = time.time()
        for key in sorted(set(keys)):
            row = db.execute(
                """SELECT coalesce(a.strength,0),coalesce(a.updated,0)
                   FROM nodes n LEFT JOIN memory_activation a ON n.id=a.obj
                   WHERE n.id=?""",
                (key,),
            ).fetchone()
            if row:
                strength = _decay(*row, now) + 1
                db.execute(
                    "INSERT OR REPLACE INTO memory_activation(obj,strength,updated) VALUES(?,?,?)",
                    (key, strength, now),
                )
                # SQLite counts even rolled-back writes in total_changes.
                store.activation_changes += 1


def hot_neighbors(store, center):
    if not store.has_table("memory_activation"):
        return {}
    now = time.time()
    scores = {}
    for key, strength, updated in store.rows(
        """SELECT a.obj,a.strength,a.updated FROM adjacency d
           JOIN memory_activation a ON a.obj=d.dst WHERE d.src=?""",
        center,
    ):
        score = _decay(strength, updated, now)
        if score >= HOT_THRESHOLD:
            scores[key] = score
    return scores
