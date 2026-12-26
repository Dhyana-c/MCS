"""Isolated turn-by-turn query-before-write Agent incremental ingestion probe.

Feeds an official LoCoMo conversation one turn at a time into a single bounded
Agent loop with read-only MCS Graph tools (``search``, ``associate``,
``events_for``, ``read_source``, ``timeline``) and one constrained write tool
(``commit_turn``). All invariants are enforced in code before commit:

- Verbatim ``quote`` matching strictly against the current turn text.
- Linking to ``existing_id`` attaches evidence without copying ``name`` into
  ``aliases`` (avoiding the merge-name pollution in ``Graph.ingest``).
- ``new_aliases`` requires word-boundary verbatim presence (ASCII), rejects
  ``alias == owner_name``, blocks same-turn duplicate owners, and blocks
  cross-turn conflicts against entities already owning the normalized alias.
- Facts require >=2 distinct resolved entity IDs; events require verbatim
  ``time`` inside ``quote`` and valid ISO intervals when supplied.
- On validation errors, nothing is committed and the Agent can self-correct
  within ``--max-steps``. If exhausted, only the verbatim source line is stored.

Zero participant names or nicknames are hardcoded in prompts or rules.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from bench.locomo.adapter import LoCoMoDialogueAdapter
from bench.locomo.agent_ingest_probe import (
    _entity_brief,
    _truncate,
    audit_graph,
    existing_alias_owners,
)
from bench.locomo.extraction_probe import alias_map
from bench.locomo.native_eval import DEFAULT_DATA, sessions
from bench.multihop_rag.full_eval import CachedMeter, CappedModel
from bench.multihop_rag.official_probe import code_fingerprint, run_lock
from mcs import Embedding, Graph, RequestBudget
from mcs.core import provenance
from mcs.core.checkpoint import write
from mcs.core.ingest import (
    GENERIC_ALIAS_BLOCKLIST,
    event_interval,
    span,
    verbatim_alias_in_text,
)
from mcs.stores.graph_store import REALITY, norm, uid

TURN_SYSTEM = (
    "You are an incremental memory-graph ingestion agent. "
    "You receive one dialogue turn or a small consecutive window of turns (plus optional "
    "read-only context from immediately preceding turns of the same session and the participant roster). "
    "Step 1: Whenever current_turn refers to people, pets, places, projects, objects, events, "
    "nicknames, or pronouns that may already exist in the memory graph, call read-only tools "
    "(search, associate, events_for, read_source, timeline) BEFORE writing so you reuse "
    "existing entity IDs (E...) instead of creating duplicates. "
    "Step 2: Call commit_turn exactly once with grounded claims extracted ONLY from current_turn:\n"
    "- entities: reuse an existing entity by setting existing_id (E...) — always reuse IDs listed "
    "in known_participants when that participant appears — OR create a new one "
    "with local_id (e.g. 'a'), name, description, and verbatim quote from current_turn. "
    "Never put aliases inside entities.\n"
    "- new_aliases: only explicit, stable alternate names/nicknames/abbreviations/IDs referring "
    "to the SAME real-world entity (owner_ref = existing_id or local_id). Never assign a "
    "vocative/nickname spoken to the listener to the speaker; never use pronouns (he/she/they), "
    "determiner/generic phrases ('the event', 'that painting', 'these kids', 'my fam', 'people'), "
    "role/possessive descriptions ('X's friend', 'their brother'), or substrings of the canonical name.\n"
    "- facts: timeless/state propositions with AT LEAST 2 DISTINCT refs (e.g., [person_id, topic_or_object_id]); "
    "never submit a 1-ref fact — declare a concrete activity/object/place/concept entity for the second endpoint. "
    "Replace pronouns in text with clear names; quote must be verbatim in current_turn.\n"
    "- events: dated/timed occurrences with verbatim quote in current_turn. `time` MUST be an "
    "actual temporal expression inside `quote` (e.g., 'yesterday', 'last week', 'Last Friday', "
    "'last year', 'ten years ago', a month/year/date) — NEVER a subject, person, noun phrase, "
    "or manner word like 'together'. Resolve relative expressions ('yesterday', 'last week', "
    "'Last Friday', 'last year', 'ten years ago') to ISO `date` (YYYY, YYYY-MM, or YYYY-MM-DD) "
    "using the turn header timestamp whenever unambiguous; otherwise leave `date` null.\n"
    "- For pure greetings/acknowledgements/chitchat with no memorable claims, ignore them: pass empty arrays and skip_reason.\n"
    "Keep the original language for proper names and verbatim quotes."
)

TURN_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search existing entities, facts, events, or chunks in the graph.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "kind": {"type": "string", "enum": ["all", "entity", "fact", "event", "chunk"]},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "associate",
            "description": "Expand one-hop neighbors of an entity E... or fact F... ID.",
            "parameters": {
                "type": "object",
                "properties": {"seed_id": {"type": "string"}},
                "required": ["seed_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "events_for",
            "description": "Sample events involving an entity E... ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_id": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 8},
                },
                "required": ["entity_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "timeline",
            "description": "Query events ordered by time, optionally filtered by entity refs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "refs": {"type": "array", "items": {"type": "string"}},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_source",
            "description": "Read original verified source text for an entity, fact, event, or chunk ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "node_id": {"type": "string"},
                    "scope": {
                        "type": "string",
                        "enum": ["quote", "context", "paragraph", "chunk", "document"],
                    },
                    "start": {"type": "integer", "minimum": 0},
                },
                "required": ["node_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "commit_turn",
            "description": "Validate and atomically commit extracted entities, aliases, facts, and events for current_turn.",
            "parameters": {
                "type": "object",
                "properties": {
                    "entities": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "local_id": {"type": "string"},
                                "existing_id": {"type": "string"},
                                "name": {"type": "string"},
                                "description": {"type": "string"},
                                "quote": {"type": "string"},
                            },
                            "required": ["quote"],
                        },
                    },
                    "new_aliases": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "owner_ref": {"type": "string"},
                                "alias": {"type": "string"},
                                "reason": {"type": "string"},
                            },
                            "required": ["owner_ref", "alias", "reason"],
                        },
                    },
                    "facts": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "refs": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "minItems": 2,
                                    "description": "At least 2 distinct entity IDs (existing E... or local_id).",
                                },
                                "quote": {"type": "string"},
                            },
                            "required": ["text", "refs", "quote"],
                        },
                    },
                    "events": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "refs": {"type": "array", "items": {"type": "string"}},
                                "quote": {"type": "string"},
                                "time": {"type": "string"},
                                "date": {"type": ["string", "null"]},
                                "through": {"type": ["string", "null"]},
                                "anchor": {"type": ["string", "null"]},
                            },
                            "required": ["text", "refs", "quote", "time"],
                        },
                    },
                    "skip_reason": {"type": "string"},
                },
                "required": ["entities", "new_aliases", "facts", "events"],
            },
        },
    },
]


def _dispatch_read_tool(graph: Graph, name: str, args: dict) -> str:
    try:
        if name == "search":
            return _truncate(
                graph.search(
                    str(args["query"]),
                    kind=args.get("kind", "all"),
                    limit=min(max(int(args.get("limit", 8)), 1), 10),
                )
            )
        if name == "associate":
            return _truncate(graph.associate(str(args["seed_id"])))
        if name == "events_for":
            return _truncate(
                graph.events_for(
                    str(args["entity_id"]),
                    limit=min(max(int(args.get("limit", 5)), 1), 8),
                )
            )
        if name == "timeline":
            return _truncate(
                graph.timeline(
                    refs=tuple(args.get("refs") or ()),
                    start=args.get("start"),
                    end=args.get("end"),
                    limit=min(max(int(args.get("limit", 8)), 1), 10),
                )
            )
        if name == "read_source":
            return _truncate(
                graph.read_source(
                    str(args["node_id"]),
                    scope=args.get("scope") or "context",
                    start=max(int(args.get("start", 0)), 0),
                )
            )
        return f"Unknown tool: {name}"
    except Exception as exc:
        return f"Tool error ({type(exc).__name__}): {exc}"


def _store_source_only(
    graph: Graph, doc_key: str, chunk_idx: str, turn_text: str, location: tuple[str, int]
) -> str:
    sha = hashlib.sha256(turn_text.encode()).hexdigest()
    source = uid("S")
    with graph.store.write() as db:
        db.execute(
            "INSERT INTO documents(id,universe,doc,chunk,hash,body) VALUES(?,?,?,?,?,?)",
            (source, REALITY, doc_key, chunk_idx, sha, turn_text),
        )
        db.execute("INSERT INTO vector_jobs VALUES(?,?,'chunk')", (source, REALITY))
        db.execute("INSERT OR IGNORE INTO source_locations VALUES(?,?,?)", (source, *location))
    return source


def validate_and_commit_turn(
    graph: Graph,
    doc_key: str,
    chunk_idx: str,
    turn_text: str,
    location: tuple[str, int],
    args: dict,
) -> tuple[dict | None, list[str]]:
    """Validate commit_turn payload strictly against turn_text and current graph state."""
    errors: list[str] = []
    entities = args.get("entities")
    new_aliases = args.get("new_aliases")
    facts = args.get("facts")
    events = args.get("events")
    if not all(isinstance(x, list) for x in (entities, new_aliases, facts, events)):
        return None, ["entities, new_aliases, facts, and events must all be arrays."]

    # 1. Validate entities (existing link vs new local entity).
    ref_to_spec: dict[str, dict] = {}
    new_specs: list[dict] = []
    existing_specs: list[dict] = []
    for i, item in enumerate(entities):
        if not isinstance(item, dict):
            errors.append(f"entities[{i}] must be an object.")
            continue
        try:
            sp = span(turn_text, item)
        except ValueError as exc:
            errors.append(f"entities[{i}]: {exc} (quote must be verbatim inside current_turn).")
            continue
        existing_id = (item.get("existing_id") or "").strip()
        local_id = (item.get("local_id") or "").strip()
        if existing_id and local_id:
            errors.append(f"entities[{i}]: set either existing_id or local_id, not both.")
            continue
        if existing_id:
            brief = _entity_brief(graph.store, existing_id)
            if not brief:
                errors.append(f"entities[{i}]: existing_id {existing_id!r} not found in graph.")
                continue
            spec = {"key": existing_id, "existing": True, "name": brief["name"], "span": sp}
            ref_to_spec[existing_id] = spec
            existing_specs.append(spec)
        elif local_id:
            name = str(item.get("name") or "").strip()
            if not name:
                errors.append(f"entities[{i}]: new entity requires non-empty name.")
                continue
            if local_id in ref_to_spec:
                errors.append(f"entities[{i}]: duplicate local_id {local_id!r}.")
                continue
            spec = {
                "local_id": local_id,
                "existing": False,
                "name": name,
                "description": str(item.get("description") or item["quote"]).strip(),
                "quote": item["quote"],
                "span": sp,
            }
            ref_to_spec[local_id] = spec
            new_specs.append(spec)
        else:
            errors.append(f"entities[{i}]: must set either existing_id or local_id.")

    # Helper: resolve a ref that is declared in entities[] or already exists in DB.
    def resolve_ref(ref: str) -> dict | None:
        if ref in ref_to_spec:
            return ref_to_spec[ref]
        if isinstance(ref, str) and ref.startswith("E"):
            brief = _entity_brief(graph.store, ref)
            if brief:
                spec = {"key": ref, "existing": True, "name": brief["name"], "span": None}
                ref_to_spec[ref] = spec
                return spec
        return None

    # 2. Validate new_aliases (word-boundary, unique owner in turn, no cross-turn conflict).
    alias_specs: list[dict] = []
    turn_alias_claims: dict[str, set[str]] = {}
    for i, item in enumerate(new_aliases):
        if not isinstance(item, dict):
            errors.append(f"new_aliases[{i}] must be an object.")
            continue
        owner_ref = str(item.get("owner_ref") or "").strip()
        alias = str(item.get("alias") or "").strip()
        spec = resolve_ref(owner_ref)
        if not spec:
            errors.append(f"new_aliases[{i}]: unknown owner_ref {owner_ref!r}.")
            continue
        folded = norm(alias)
        if not folded:
            errors.append(f"new_aliases[{i}]: empty alias.")
            continue
        if folded == norm(spec["name"]):
            errors.append(f"new_aliases[{i}]: alias {alias!r} duplicates canonical name.")
            continue
        if folded in GENERIC_ALIAS_BLOCKLIST:
            errors.append(
                f"new_aliases[{i}]: alias {alias!r} is a generic pronoun/determiner, not a stable alias."
            )
            continue
        if not verbatim_alias_in_text(alias, turn_text):
            errors.append(
                f"new_aliases[{i}]: alias {alias!r} not found verbatim (word boundary) in current_turn."
            )
            continue
        owners_now = existing_alias_owners(graph.store, alias)
        owner_id = spec["key"] if spec["existing"] else f"local:{spec['local_id']}"
        other_db = [eid for eid in owners_now if not (spec["existing"] and eid == spec["key"])]
        if other_db:
            briefs = [_entity_brief(graph.store, eid) for eid in other_db[:3]]
            desc = "; ".join(f"{b['id']} ({b['name']}: {b['description'][:40]})" for b in briefs if b)
            errors.append(
                f"new_aliases[{i}]: alias {alias!r} already belongs to {desc}. "
                "Inspect read_source before deciding; link to that existing_id or drop this alias."
            )
            continue
        turn_alias_claims.setdefault(folded, set()).add(owner_id)
        if spec["existing"] and spec["key"] in owners_now:
            # Already stored on this exact entity; idempotent skip.
            continue
        alias_specs.append({"spec": spec, "alias": alias, "folded": folded})

    for folded, owners in turn_alias_claims.items():
        if len(owners) > 1:
            errors.append(
                f"new_aliases conflict: normalized alias {folded!r} assigned to multiple entities {sorted(owners)}."
            )

    # 3. Validate facts (>=2 distinct resolved entities, verbatim quote).
    fact_specs: list[dict] = []
    for i, item in enumerate(facts):
        if not isinstance(item, dict):
            errors.append(f"facts[{i}] must be an object.")
            continue
        try:
            sp = span(turn_text, item)
        except ValueError as exc:
            errors.append(f"facts[{i}]: {exc} (quote must be verbatim inside current_turn).")
            continue
        text = str(item.get("text") or "").strip()
        refs = item.get("refs")
        if not text or not isinstance(refs, list):
            errors.append(f"facts[{i}]: requires non-empty text and refs list.")
            continue
        resolved_specs = []
        missing = []
        for r in refs:
            sr = resolve_ref(str(r))
            if sr is None:
                missing.append(r)
            else:
                resolved_specs.append(sr)
        if missing:
            errors.append(f"facts[{i}]: unresolved refs {missing}.")
            continue
        distinct_ids = {s["key"] if s["existing"] else f"local:{s['local_id']}" for s in resolved_specs}
        if len(distinct_ids) < 2:
            errors.append(f"facts[{i}]: requires at least 2 distinct entity refs.")
            continue
        fact_specs.append({"text": text, "refs": resolved_specs, "span": sp})

    # 4. Validate events (verbatim quote, verbatim time inside quote, valid ISO interval).
    event_specs: list[dict] = []
    for i, item in enumerate(events):
        if not isinstance(item, dict):
            errors.append(f"events[{i}] must be an object.")
            continue
        try:
            sp = span(turn_text, item)
        except ValueError as exc:
            errors.append(f"events[{i}]: {exc} (quote must be verbatim inside current_turn).")
            continue
        t_raw = str(item.get("time") or "").strip()
        if not t_raw or t_raw not in item["quote"]:
            errors.append(f"events[{i}]: time {t_raw!r} must appear verbatim inside event quote.")
            continue
        entity_names_in_turn = {norm(spec["name"]) for spec in ref_to_spec.values()}
        if (
            len(t_raw) > 40
            or any(ch in t_raw for ch in ("!", "?", "\n"))
            or norm(t_raw) in GENERIC_ALIAS_BLOCKLIST
            or norm(t_raw) in entity_names_in_turn
        ):
            errors.append(
                f"events[{i}]: time {t_raw!r} is not a concise temporal expression."
            )
            continue
        try:
            start, end, precision = event_interval(item)
        except (ValueError, TypeError) as exc:
            errors.append(f"events[{i}]: invalid date/through ({exc}).")
            continue
        refs = item.get("refs")
        if not isinstance(refs, list):
            errors.append(f"events[{i}]: refs must be a list.")
            continue
        resolved_specs = []
        missing = []
        for r in refs:
            sr = resolve_ref(str(r))
            if sr is None:
                missing.append(r)
            else:
                resolved_specs.append(sr)
        if missing:
            errors.append(f"events[{i}]: unresolved refs {missing}.")
            continue
        event_specs.append(
            {
                "quote": item["quote"],
                "refs": resolved_specs,
                "time": t_raw,
                "start": start,
                "end": end,
                "precision": precision,
                "anchor": item.get("anchor") or None,
                "span": sp,
            }
        )

    if errors:
        return None, errors

    # Atomic commit. Note: linking existing_id NEVER copies item["name"] into aliases!
    sha = hashlib.sha256(turn_text.encode()).hexdigest()
    source = uid("S")
    created_entities = []
    linked_entities = []
    written_facts = []
    written_events = []
    written_aliases = []
    with graph.store.write() as db:
        db.execute(
            "INSERT INTO documents(id,universe,doc,chunk,hash,body) VALUES(?,?,?,?,?,?)",
            (source, REALITY, doc_key, chunk_idx, sha, turn_text),
        )
        db.execute("INSERT INTO vector_jobs VALUES(?,?,'chunk')", (source, REALITY))
        db.execute("INSERT OR IGNORE INTO source_locations VALUES(?,?,?)", (source, *location))

        def attach(key: str, sp_pair: tuple[int, int], kind: str):
            db.execute(
                "INSERT OR IGNORE INTO evidence VALUES(?,?,?,?)",
                (key, source, sp_pair[0], sp_pair[1]),
            )
            db.execute(
                "INSERT OR IGNORE INTO vector_jobs SELECT ?,?,? WHERE NOT EXISTS (SELECT 1 FROM vectors WHERE obj=?)",
                (key, REALITY, kind, key),
            )

        for spec in new_specs:
            key = graph.store.entity(
                REALITY,
                spec["name"],
                spec["description"],
                [source, spec["local_id"], spec["name"], spec["quote"]],
                (),
            )
            spec["key"] = key
            created_entities.append(key)
            attach(key, spec["span"], "entity")

        for spec in existing_specs:
            key = spec["key"]
            linked_entities.append(key)
            attach(key, spec["span"], "entity")

        for a in alias_specs:
            owner_key = a["spec"]["key"]
            graph.store.aliases(REALITY, owner_key, [a["alias"]])
            written_aliases.append([owner_key, a["alias"]])

        for f in fact_specs:
            keys = {s["key"] for s in f["refs"]}
            if len(keys) < 2:
                continue
            key = graph.store.fact(REALITY, f["text"], keys)
            written_facts.append(key)
            attach(key, f["span"], "fact")

        for ev in event_specs:
            keys = [s["key"] for s in ev["refs"]]
            key = graph.store.event(
                REALITY,
                ev["quote"],
                keys,
                "calendar",
                ev["start"],
                ev["end"],
                ev["time"],
                ev["precision"],
                ev["anchor"],
            )
            written_events.append(key)
            attach(key, ev["span"], "event")

    return {
        "source": source,
        "created_entities": created_entities,
        "linked_entities": linked_entities,
        "aliases_written": written_aliases,
        "facts_written": written_facts,
        "events_written": written_events,
        "skip_reason": args.get("skip_reason") or "",
    }, []


def run_turn_agent(
    graph: Graph,
    model,
    roster: str,
    prev_turns: list[str],
    turn_text: str,
    doc_name: str,
    doc_key: str,
    chunk_idx: str,
    location: tuple[str, int],
    *,
    known_participants: list[dict] | None = None,
    max_steps: int = 7,
) -> dict:
    """Run one bounded query-before-write Agent loop for a single dialogue turn."""
    payload = {
        "session": doc_name,
        "turn_index": int(chunk_idx),
        "participants_roster": roster,
        "known_participants": known_participants or [],
        "prev_turns_readonly": prev_turns,
        "current_turn": turn_text,
    }
    messages = [
        {"role": "system", "content": TURN_SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    commit_only_tools = [t for t in TURN_TOOLS if t["function"]["name"] == "commit_turn"]
    tool_counts: Counter[str] = Counter()
    validation_retries = 0
    error_samples: list[list[str]] = []
    tokens = 0
    commit_result = None
    termination = "max_steps"
    steps_used = 0

    for _ in range(max_steps):
        steps_used += 1
        is_final = steps_used == max_steps
        if is_final:
            messages.append(
                {
                    "role": "user",
                    "content": "FINAL STEP: Stop searching and call commit_turn now with grounded claims (or empty arrays + skip_reason).",
                }
            )
        assistant = model.chat(messages, commit_only_tools if is_final else TURN_TOOLS)
        usage = assistant.trace.token_usage if assistant.trace else None
        if usage:
            tokens += (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)
        entry = {"role": "assistant", "content": assistant.content}
        if assistant.tool_calls:
            entry["tool_calls"] = assistant.tool_calls
        messages.append(entry)
        if not assistant.tool_calls:
            messages.append(
                {"role": "user", "content": "Call commit_turn now with grounded claims or skip_reason."}
            )
            continue
        for call in assistant.tool_calls:
            fn = call.get("function", {})
            name = fn.get("name", "")
            raw_args = fn.get("arguments", "{}")
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except ValueError as exc:
                result = f"Invalid JSON arguments: {exc}"
                messages.append(
                    {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                )
                continue
            tool_counts[name] += 1
            if name == "commit_turn":
                committed, errs = validate_and_commit_turn(
                    graph, doc_key, chunk_idx, turn_text, location, args
                )
                if errs:
                    validation_retries += 1
                    error_samples.append(errs[:5])
                    result = "VALIDATION FAILED — nothing written. Fix these errors and retry commit_turn:\n- " + "\n- ".join(errs)
                    messages.append(
                        {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                    )
                else:
                    commit_result = committed
                    termination = "committed"
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id", ""),
                            "content": json.dumps({"status": "committed", **committed}, ensure_ascii=False),
                        }
                    )
                    break
            else:
                result = _dispatch_read_tool(graph, name, args)
                messages.append(
                    {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                )
        if commit_result is not None:
            break

    if commit_result is None:
        source = _store_source_only(graph, doc_key, chunk_idx, turn_text, location)
        commit_result = {
            "source": source,
            "created_entities": [],
            "linked_entities": [],
            "aliases_written": [],
            "facts_written": [],
            "events_written": [],
            "skip_reason": "uncommitted_max_steps",
        }

    return {
        "session": doc_name,
        "turn_index": int(chunk_idx),
        "termination": termination,
        "steps": steps_used,
        "tokens": tokens,
        "validation_retries": validation_retries,
        "error_samples": error_samples,
        "tool_counts": dict(tool_counts),
        "commit": commit_result,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--data", type=Path, default=DEFAULT_DATA)
    p.add_argument("--sample", default="conv-26")
    p.add_argument("--max-sessions", type=int, default=None, help="Limit sessions (default: all).")
    p.add_argument("--max-turns", type=int)
    p.add_argument(
        "--window-turns",
        type=int,
        default=1,
        help="Consecutive turns per Agent call (1=per turn, 4-6=micro-window to reduce cost).",
    )
    p.add_argument("--prev-window", type=int, default=2)
    p.add_argument("--max-steps", type=int, default=7)
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--cap", type=int, default=2_000_000)
    p.add_argument(
        "--auto-split",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run incremental directional compaction (graph.maintain) after each committed window (use --no-auto-split to disable).",
    )
    p.add_argument("--maintain-rounds", type=int, default=2)
    p.add_argument(
        "--summarize-hubs",
        action="store_true",
        help="Build derived L2 G->F hub summaries after ingestion completes.",
    )
    p.add_argument(
        "--checkpoints",
        action="store_true",
        help="Build model-decided incremental checkpoint summaries after ingestion completes.",
    )
    p.add_argument("--known-alias", action="append", default=[], help="Offline diagnostics only")
    args = p.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        run(args)


def run(args):
    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")
    raw = args.data.read_bytes()
    record = next(d for d in json.loads(raw) if d["sample_id"] == args.sample)
    conv = record["conversation"]
    identities = {conv["speaker_a"]: "P1", conv["speaker_b"]: "P2"}
    roster = f"Conversation {args.sample}, participants P1={conv['speaker_a']}, P2={conv['speaker_b']}."
    labels = alias_map(conv, args.known_alias)

    session_rows = list(sessions(record, speaker_identity=True, chunk_chars=1400))
    if args.max_sessions:
        session_rows = session_rows[: args.max_sessions]
    session_window_texts: dict[str, list[str]] = {}
    session_turn_lines: dict[str, list[str]] = {}
    jobs = []
    if args.window_turns < 1:
        raise ValueError("--window-turns must be >= 1")
    for doc_name, _, turns in session_rows:
        ts = conv[doc_name + "_date_time"]
        lines = []
        for t in turns:
            line = f"[{ts}] Speaker {identities[t.speaker]} ({t.speaker}): {t.text}"
            if t.caption:
                line += f" [shared image: {t.caption}]"
            line += "\n"
            lines.append(line)
        session_turn_lines[doc_name] = lines
        parts = []
        pos = 0
        for win_idx, start in enumerate(range(0, len(lines), args.window_turns)):
            block = "".join(lines[start : start + args.window_turns])
            parts.append(block)
            jobs.append((doc_name, str(win_idx), block, pos, start, start + len(lines[start : start + args.window_turns])))
            pos += len(block)
        session_window_texts[doc_name] = parts
    if args.max_turns:
        jobs = jobs[: args.max_turns]

    config = dict(
        sample=args.sample,
        data_sha=hashlib.sha256(raw).hexdigest(),
        max_sessions=args.max_sessions,
        window_turns=args.window_turns,
        turns=len(jobs),
        prev_window=args.prev_window,
        max_steps=args.max_steps,
        model=args.model,
        base_url=args.base_url,
        window=args.window,
        cap=args.cap,
        auto_split=args.auto_split,
        maintain_rounds=args.maintain_rounds,
        summarize_hubs=args.summarize_hubs,
        checkpoints=args.checkpoints,
        code=code_fingerprint(),
        runner=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    write(args.folder / "config.json", config)

    db_path = args.folder / "graph.db"
    if db_path.exists():
        raise ValueError(f"Output DB already exists: {db_path}; use a fresh folder")
    model = CappedModel(
        SimpleNamespace(
            model=args.model, base_url=args.base_url, folder=args.folder, cap=args.cap, window=args.window
        )
    )
    meter = CachedMeter(Embedding(timeout=60))
    if meter.encode(["health"]).shape != (1, 1024):
        raise ValueError("Expected BGE-M3 embedding service")
    graph = Graph(
        str(db_path),
        llm=model,
        embedding=meter,
        budget=RequestBudget(window=args.window, strict=False, output=8192),
    )

    log_path = args.folder / "turns.jsonl"
    tool_totals: Counter[str] = Counter()
    term_totals: Counter[str] = Counter()
    retries_total = 0
    maint_cuts_total = 0
    maint_failed_total = 0
    started = time.monotonic()
    try:
        manifests: dict[str, tuple[str, str]] = {}
        participant_ids: dict[str, str] = {}
        for pos, (doc_name, chunk_idx, block, offset, start_t, end_t) in enumerate(jobs):
            if doc_name not in manifests:
                parts = session_window_texts[doc_name]
                with graph.lock:
                    manifests[doc_name] = provenance.manifest(
                        graph.store, "".join(parts), doc_name, REALITY, None, parts
                    )
            original, doc_key = manifests[doc_name]
            prev = [
                ln.strip()
                for ln in session_turn_lines[doc_name][max(0, start_t - args.prev_window) : start_t]
            ]
            known = [
                {"participant_label": identities[name], "name": name, "existing_id": eid}
                for name, eid in participant_ids.items()
            ]
            rec = run_turn_agent(
                graph,
                model,
                roster,
                prev,
                block,
                doc_name,
                doc_key,
                chunk_idx,
                (original, offset),
                known_participants=known,
                max_steps=args.max_steps,
            )
            # Track first created canonical entity per conversation participant (generic metadata).
            for speaker_name in identities:
                if speaker_name in participant_ids:
                    continue
                row = graph.store.rows(
                    "SELECT id FROM nodes WHERE universe=? AND kind='entity' AND lower(name)=? ORDER BY rowid LIMIT 1",
                    REALITY,
                    speaker_name.casefold(),
                )
                if row:
                    participant_ids[speaker_name] = row[0][0]
            rec["turn_span"] = [start_t, end_t]
            if args.auto_split and rec["termination"] == "committed":
                changed = (
                    set(rec["commit"]["created_entities"])
                    | set(rec["commit"]["linked_entities"])
                    | set(rec["commit"]["facts_written"])
                )
                if changed:
                    try:
                        maint = graph.maintain(
                            apply=True, rounds=args.maintain_rounds, centers=changed
                        )
                        rec["maintenance"] = maint
                        maint_cuts_total += sum(v["cuts"] for v in maint.values())
                        maint_failed_total += sum(v["failed_reviews"] for v in maint.values())
                    except Exception as exc:
                        rec["maintenance_error"] = type(exc).__name__
                        maint_failed_total += 1
            if graph.index.encoder:
                graph.index.refresh(16)
            tool_totals.update(rec["tool_counts"])
            term_totals[rec["termination"]] += 1
            retries_total += rec["validation_retries"]
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if (pos + 1) % 10 == 0 or pos + 1 == len(jobs):
                state = {
                    "completed": pos + 1,
                    "total": len(jobs),
                    "charged": model.counts["charged"],
                    "retries": retries_total,
                    "committed": term_totals["committed"],
                    "maintenance_cuts": maint_cuts_total,
                }
                write(args.folder / "progress.json", state)
                print(state, flush=True)

        adapter = LoCoMoDialogueAdapter()
        derived: dict[str, object] = {}
        derived["frames"] = len(graph.build_frames(adapter=adapter))
        derived["catalog"] = sum(graph.build_catalog(adapter=adapter).values())
        if args.summarize_hubs:
            hub_rep = graph.summarize_hubs()
            derived["hub_summaries"] = {
                "hubs": len(hub_rep),
                "groups": sum(v["groups"] for v in hub_rep.values()),
            }
        if args.checkpoints:
            cp_rep = graph.build_checkpoints()
            derived["checkpoints"] = {
                "docs": len(cp_rep),
                "saved": sum(v["saved"] for v in cp_rep.values()),
            }
        audit = audit_graph(graph, labels)
        report = {
            "config": config,
            "seconds": round(time.monotonic() - started, 2),
            "usage": dict(model.counts),
            "terminations": dict(term_totals),
            "validation_retries": retries_total,
            "maintenance_cuts": maint_cuts_total,
            "maintenance_failed": maint_failed_total,
            "tool_counts": dict(tool_totals),
            "derived": derived,
            "graph_audit": audit,
            "vector_errors": meter.errors,
        }
        write(args.folder / "report.json", report)
        print("Done:", json.dumps(audit["offline_participant_alias_stats"]), flush=True)
        print("Participant counts:", audit["participant_counts"], flush=True)
    finally:
        graph.shutdown()


if __name__ == "__main__":
    main()
