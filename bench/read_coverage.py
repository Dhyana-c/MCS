"""Offline coverage audit of a query result directory and its source DB.

Count a read once, even when it returned multiple spans. A read covered before
the current model turn takes precedence over a duplicate in the same batch.
Old observations need no migration, but cannot establish model turn boundaries.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from mcs_agent.focus import QueryState


def audit_reads(observations, locations):
    """Use the same half-open interval union as the agent, within one query."""
    counts = Counter(questions=1)
    seen = defaultdict(list)
    turns = defaultdict(list)
    for ref in sorted(observations, key=lambda r: int(r[1:])):
        item = observations[ref]
        if item["tool"] != "read_source" or not item.get("spans"):
            continue
        turn = item.get("turn")
        intervals = []
        for span in item["spans"]:
            sid = span["source"]
            coord = span["coordinates"]
            start, end = span["start"], span["end"]
            if sid in locations:
                doc, pos = locations[sid]
                if coord == "chunk":
                    start += pos
                    end += pos
            else:
                doc = (sid, coord)
            intervals.append((doc, start, end))

        # Do not credit earlier spans from inside the very same call.
        covered = True
        prior_turn = True
        unknown_turn = False
        for doc, start, end in intervals:
            history = seen[doc]
            gaps, _ = QueryState._uncovered_parts(start, end, history)
            if gaps:
                covered = False
                continue
            counts["covered_spans"] += 1
            if turn is not None:
                known = [iv for iv in history if iv[2] > 0]
                older = [iv for iv in known if iv[2] < turn]
                if QueryState._uncovered_parts(start, end, older)[0]:
                    prior_turn = False
                    if QueryState._uncovered_parts(start, end, known)[0]:
                        unknown_turn = True

        for doc, start, end in intervals:
            seen[doc].append((start, end, turn or 0))
        counts["spans"] += len(intervals)
        counts["reads"] += 1
        if not covered:
            counts["new"] += 1
        elif turn is None or unknown_turn:
            counts["unknown_turn"] += 1
        elif prior_turn:
            counts["earlier_turn"] += 1
        else:
            counts["same_turn"] += 1
        if turn is not None:
            turns[turn].append(covered)
        if "duplicate_read" in item and item["duplicate_read"] != covered:
            counts["trace_mismatch"] += 1
    counts["read_turns"] = len(turns)
    counts["duplicate_only_read_turns"] = sum(all(flags) for flags in turns.values())
    return counts


def audit_folder(folder: Path, graph: Path):
    with closing(sqlite3.connect(graph.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        locations = {
            sid: (oid, pos)
            for sid, oid, pos in db.execute("SELECT source, original, pos FROM source_locations")
        }
    for path in sorted(folder.glob("*.json")):
        row = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(row, dict):
            continue
        trace = row.get("snapshot", {}).get("trace", row)
        if "observations" in trace:
            yield path.stem, audit_reads(trace["observations"], locations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--graph", type=Path, help="Defaults to graph.db in the result folder")
    args = parser.parse_args()
    total = Counter()
    for _, row in audit_folder(args.folder, args.graph or args.folder / "graph.db"):
        total.update(row)
    if not total:
        parser.error("No per-question observations found")
    print(json.dumps(total, sort_keys=True))


if __name__ == "__main__":
    main()
