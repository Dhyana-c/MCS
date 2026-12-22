"""Isolated A/B probe for incremental, query-before-write Agent alias verification.

Tests three sequential ingestion modes on an official LoCoMo conversation without
modifying the production ``mcs/`` pipeline:

- ``gate-only``: reuse cached extractions, strip raw aliases before commit, and
  apply only deterministic hard gates (same-chunk / cross-chunk conflict drops).
- ``agent``: reuse cached extractions, strip raw aliases before commit, apply hard
  gates, and invoke a bounded read-only MCS Graph Agent to verify new or
  conflicting aliases before writing them.
- ``fresh-agent``: same as ``agent``, plus sequential contextual extraction using
  a bounded trailing window from the previous chunk and clean entities recalled
  from the growing graph. Quotes remain strictly validated against the current chunk.

No participant names or nicknames are hardcoded in prompts or rules. Any
``--known-alias`` values are used exclusively for post-hoc offline diagnostics.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from bench.locomo.extraction_probe import alias_map, cache_name
from bench.locomo.native_eval import (
    DEFAULT_DATA,
    SpeakerIdentityModel,
    participant_resolve_prompt,
    sessions,
)
from bench.multihop_rag.full_eval import CachedMeter, CappedModel
from bench.multihop_rag.official_probe import code_fingerprint, run_lock
from mcs import Embedding, Graph, RequestBudget
from mcs.core import provenance
from mcs.core.bulk import isolate_invalid
from mcs.core.checkpoint import read, write
from mcs.core.ingest import (
    EXTRACT,
    GENERIC_ALIAS_BLOCKLIST,
    validate,
    verbatim_alias_in_text,
)
from mcs.core.request_budget import BudgetError, request_scope
from mcs.stores.graph_store import REALITY, norm

MAX_TOOL_OUTPUT_CHARS = 2400

VERIFY_SYSTEM = (
    "You are an incremental memory-graph verification agent. "
    "Before new entity aliases are persisted into the graph, verify who each alias "
    "actually refers to in the current chunk. "
    "Use the read-only graph tools (search, associate, events_for, read_source) when "
    "prior sessions or original lines help resolve ambiguous names, nicknames, pronouns, "
    "or conflicts. Do not guess. "
    "Rules: "
    "(1) An alias must refer to the SAME real-world entity as owner_id — not someone the "
    "entity merely addresses, mentions, or is related to, and not a role/possessive/description phrase "
    "(such as \"X's friend\", \"X's mind\", \"my fam\", \"their brother\", or a generic label). "
    "(2) Reject determiner+noun phrases ('the event', 'that painting', 'these kids', 'the support group', "
    "'those young folks'), pronouns ('they', 'them', 'it'), and descriptive verb phrases ('taking care of ourselves'). "
    "Accept only proper names, nicknames, stable abbreviations, or explicit participant/entity IDs. "
    "(3) If a nickname/alias appears inside someone's utterance addressing the listener, "
    "assign it to the listener's entity ID (only if present in allowed_owners), or reject it. "
    "(4) Do not assign the same normalized alias to two distinct entity IDs. "
    "(5) When uncertain or lacking standalone verbatim support, choose action='reject'. "
    "When finished, call submit_alias_decisions exactly once covering every item_id."
)

VERIFY_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search existing entities, facts, events, or chunks in the memory graph.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["all", "entity", "fact", "event", "chunk"],
                    },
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
            "name": "submit_alias_decisions",
            "description": "Submit final verification decisions for all pending alias items.",
            "parameters": {
                "type": "object",
                "properties": {
                    "decisions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item_id": {"type": "string"},
                                "action": {"type": "string", "enum": ["assign", "reject"]},
                                "owner_id": {"type": "string"},
                                "reason": {"type": "string"},
                            },
                            "required": ["item_id", "action", "reason"],
                        },
                    }
                },
                "required": ["decisions"],
            },
        },
    },
]


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    text = str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


def _entity_brief(store, key: str) -> dict | None:
    rows = store.rows("SELECT id, name, content FROM nodes WHERE id=? AND kind='entity'", key)
    if not rows:
        return None
    eid, name, content = rows[0]
    aliases = [r[0] for r in store.rows("SELECT name FROM aliases WHERE entity=? ORDER BY name", eid)]
    return {"id": eid, "name": name, "description": (content or "")[:120], "aliases": aliases[:10]}


def existing_alias_owners(store, alias: str, universe: str = REALITY) -> list[str]:
    key = norm(alias)
    if not key:
        return []
    return sorted(
        {
            r[0]
            for r in store.rows(
                "SELECT entity FROM aliases WHERE universe=? AND name=?", universe, key
            )
        }
    )


def strip_aliases(data: dict) -> tuple[dict, dict[str, list[str]]]:
    """Return a copy of extraction JSON with aliases cleared, plus raw aliases by local ID."""
    raw: dict[str, list[str]] = {}
    entities = []
    for item in data["entities"]:
        raw[item["id"]] = [
            a.strip() for a in item.get("aliases", []) if isinstance(a, str) and a.strip()
        ]
        entities.append({**item, "aliases": []})
    return {**data, "entities": entities}, raw


def recall_context_entities(graph: Graph, text: str, *, limit: int = 12) -> list[dict]:
    """Recall bounded, existing entities relevant to the current chunk for contextual extract."""
    seen: list[str] = []
    lower = text.casefold()
    # Exact alias/name presence in the chunk (prefer longest matches, cap total).
    rows = graph.store.rows(
        """SELECT a.entity, a.name, count(*) AS deg
        FROM aliases a
        LEFT JOIN fact_entities f ON f.entity = a.entity
        WHERE a.universe=? AND length(a.name) >= 2
        GROUP BY a.entity, a.name
        ORDER BY deg DESC, length(a.name) DESC""",
        REALITY,
    )
    # Count how many entities share each alias so ambiguous aliases are flagged/omitted.
    owners_by_alias: dict[str, set[str]] = {}
    for eid, al, _ in rows:
        owners_by_alias.setdefault(al, set()).add(eid)
    for eid, al, _ in rows:
        if len(seen) >= limit:
            break
        if len(owners_by_alias.get(al, ())) > 1:
            continue
        pattern = r"(?<!\w)" + re.escape(al) + r"(?!\w)" if al.isascii() else re.escape(al)
        if re.search(pattern, lower) and eid not in seen:
            seen.append(eid)
    if len(seen) < limit and graph.index.encoder is not None:
        dense = graph.index.candidates([text[:1000]], REALITY, "entity", limit, min_score=0.55)[0]
        for eid, _ in dense:
            if len(seen) >= limit:
                break
            if eid not in seen:
                seen.append(eid)
    briefs = []
    for eid in seen:
        info = _entity_brief(graph.store, eid)
        if info:
            # Expose only non-ambiguous aliases as clean prior context.
            info["aliases"] = [
                a for a in info["aliases"] if len(owners_by_alias.get(a, ())) <= 1
            ]
            briefs.append(info)
    return briefs


def build_contextual_extract_prompt(
    chunk_text: str, prev_tail: str, known_entities: list[dict]
) -> str:
    """Wrap read-only prior context around the current chunk; quotes must come from target."""
    if not prev_tail and not known_entities:
        return chunk_text
    sections = []
    if known_entities:
        sections.append(
            "【参考：图中已有实体（仅供消歧与复用身份，勿重复抽取未在当前片段出现的旧事实）】\n"
            + json.dumps(known_entities, ensure_ascii=False)
        )
    if prev_tail:
        sections.append(
            "【参考：紧邻前文尾段（仅供衔接语境与确认指代，禁止从中抽取实体/事实/事件或复制引文）】\n"
            + prev_tail
        )
    sections.append(
        "【当前片段（所有实体、事实、事件的 quote 必须逐字连续来自此片段内）】\n" + chunk_text
    )
    return "\n\n".join(sections)


def extract_with_context(writer, chunk_text: str, prev_tail: str, known_entities: list[dict], path: Path) -> dict:
    """Extract strictly validated claims from chunk_text with optional read-only context."""
    if path.exists():
        result = read(path)
        validate(chunk_text, result)
        return result
    prompt = build_contextual_extract_prompt(chunk_text, prev_tail, known_entities)
    best = None
    for attempt in range(4):
        try:
            with request_scope(writer.budget):
                data = writer.ask(EXTRACT, prompt)
            result = isolate_invalid(chunk_text, data)
            if result.get("rejected"):
                if best is None or len(result["rejected"]) < len(best["rejected"]):
                    best = result
                if attempt < 1 or (not best["entities"] and attempt < 3):
                    raise ValueError("Invalid evidence")
                result = best
            validate(chunk_text, result)
            write(path, result)
            return result
        except BudgetError:
            raise
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            if attempt == 3:
                if best is None:
                    best = dict(
                        entities=[],
                        facts=[],
                        events=[],
                        rejected=[
                            dict(section="unparsed_chunk", error=type(exc).__name__, attempts=4)
                        ],
                    )
                write(path, best)
                return best
            prompt = (
                f"重新抽取。上次未通过校验 ({type(exc).__name__})。"
                "只输出合法 JSON；quote 必须从【当前片段】连续复制（不可从参考前文复制），"
                "time 必须出现在自己的 quote 中，所有 refs 必须已声明。\n\n"
                + build_contextual_extract_prompt(chunk_text, prev_tail, known_entities)
            )
    raise AssertionError("unreachable")


def collect_alias_candidates(
    chunk_text: str,
    entities: list[dict],
    raw_aliases: dict[str, list[str]],
    refs: dict[str, str],
    store,
    *,
    verify_scope: str = "all-new",
) -> tuple[list[dict], list[dict], list[dict]]:
    """Classify proposed aliases into auto-dropped, auto-approved, and pending verification.

    Returns ``(dropped, auto_approved, pending)``.
    """
    # Map normalized alias -> distinct resolved owner IDs proposed in this chunk.
    chunk_claims: dict[str, set[str]] = {}
    for item in entities:
        owner_id = refs[item["id"]]
        for alias in raw_aliases.get(item["id"], ()):
            folded = norm(alias)
            if folded and folded != norm(item["name"]):
                chunk_claims.setdefault(folded, set()).add(owner_id)

    dropped: list[dict] = []
    auto_approved: list[dict] = []
    pending: list[dict] = []
    seen_pair: set[tuple[str, str]] = set()
    for item in entities:
        owner_id = refs[item["id"]]
        for alias in raw_aliases.get(item["id"], ()):
            folded = norm(alias)
            if not folded or folded == norm(item["name"]):
                continue
            pair = (owner_id, folded)
            if pair in seen_pair:
                continue
            seen_pair.add(pair)
            flags = []
            if folded in GENERIC_ALIAS_BLOCKLIST:
                dropped.append(
                    {"owner_id": owner_id, "entity": item["name"], "alias": alias, "reason": "generic_pronoun_or_determiner"}
                )
                continue
            if not verbatim_alias_in_text(alias, chunk_text):
                dropped.append(
                    {"owner_id": owner_id, "entity": item["name"], "alias": alias, "reason": "not_verbatim_in_chunk"}
                )
                continue
            existing_owners = existing_alias_owners(store, alias)
            other_chunk_owners = sorted(chunk_claims.get(folded, set()) - {owner_id})
            other_db_owners = sorted(set(existing_owners) - {owner_id})
            if other_chunk_owners:
                flags.append("same_chunk_multiple_owners")
            if other_db_owners:
                flags.append("already_owned_by_other_entity")
            already_on_owner = owner_id in existing_owners
            if already_on_owner and not flags:
                # Already verified on this exact entity with zero conflict.
                continue
            if verify_scope == "conflict" and not flags:
                auto_approved.append(
                    {"owner_id": owner_id, "entity": item["name"], "alias": alias, "reason": "no_conflict"}
                )
                continue
            pending.append(
                {
                    "item_id": f"c{len(pending)}",
                    "alias": alias,
                    "normalized": folded,
                    "proposed_owner_id": owner_id,
                    "proposed_owner_name": item["name"],
                    "proposed_quote": item["quote"],
                    "flags": flags,
                    "other_chunk_owners": other_chunk_owners,
                    "existing_db_owners": other_db_owners,
                    "already_on_owner": already_on_owner,
                }
            )
    return dropped, auto_approved, pending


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
        if name == "read_source":
            return _truncate(
                graph.read_source(
                    str(args["node_id"]),
                    scope=args.get("scope") or "context",
                    start=max(int(args.get("start", 0)), 0),
                )
            )
        return f"Unknown read tool: {name}"
    except Exception as exc:
        return f"Tool error ({type(exc).__name__}): {exc}"


def verify_aliases_with_agent(
    graph: Graph,
    model,
    chunk_text: str,
    prev_tail: str,
    doc: str,
    chunk: str,
    pending: list[dict],
    refs: dict[str, str],
    *,
    max_steps: int = 4,
) -> dict:
    """Run a bounded read-only Agent loop to approve/reassign/reject pending aliases."""
    allowed_owner_ids: set[str] = set(refs.values())
    for item in pending:
        allowed_owner_ids.update(item["existing_db_owners"])
        allowed_owner_ids.update(item["other_chunk_owners"])
    allowed_owners = [
        brief for eid in sorted(allowed_owner_ids) if (brief := _entity_brief(graph.store, eid))
    ]
    payload = {
        "doc": doc,
        "chunk": chunk,
        "prev_tail_readonly": prev_tail or None,
        "current_chunk": chunk_text,
        "allowed_owners": allowed_owners,
        "pending_aliases": pending,
    }
    messages = [
        {"role": "system", "content": VERIFY_SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    tool_counts: Counter[str] = Counter()
    tool_log: list[dict] = []
    tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    submitted: list[dict] | None = None
    termination = "max_steps"

    for step in range(max_steps):
        assistant = model.chat(messages, VERIFY_TOOLS)
        usage = assistant.trace.token_usage if assistant.trace else None
        if usage:
            prompt_tokens += usage.prompt_tokens or 0
            completion_tokens += usage.completion_tokens or 0
            tokens += (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)
        entry = {"role": "assistant", "content": assistant.content}
        if assistant.tool_calls:
            entry["tool_calls"] = assistant.tool_calls
        messages.append(entry)
        if not assistant.tool_calls:
            # Force one explicit tool submission reminder if turns remain.
            messages.append(
                {
                    "role": "user",
                    "content": "Call submit_alias_decisions with every pending item_id now.",
                }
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
                tool_log.append({"step": step, "tool": name, "args": raw_args, "error": result})
                messages.append(
                    {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                )
                continue
            tool_counts[name] += 1
            if name == "submit_alias_decisions":
                raw_decisions = args.get("decisions")
                if isinstance(raw_decisions, list):
                    submitted = raw_decisions
                    termination = "submitted"
                    tool_log.append({"step": step, "tool": name, "count": len(raw_decisions)})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id", ""),
                            "content": "Decisions recorded.",
                        }
                    )
                else:
                    result = "Expected decisions to be a list."
                    tool_log.append({"step": step, "tool": name, "error": result})
                    messages.append(
                        {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                    )
                continue
            result = _dispatch_read_tool(graph, name, args)
            tool_log.append(
                {"step": step, "tool": name, "args": args, "result_chars": len(result)}
            )
            messages.append(
                {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
            )
        if submitted is not None:
            break

    # Validate submitted decisions strictly in code (fail closed on anything missing/invalid).
    by_id = {item["item_id"]: item for item in pending}
    chosen_by_alias: dict[str, set[str]] = {}
    resolved: dict[str, dict] = {}
    for dec in submitted or []:
        if not isinstance(dec, dict):
            continue
        item_id = dec.get("item_id")
        if item_id not in by_id or item_id in resolved:
            continue
        item = by_id[item_id]
        action = dec.get("action")
        reason = str(dec.get("reason") or "").strip()
        if action == "reject":
            resolved[item_id] = {
                "item_id": item_id,
                "alias": item["alias"],
                "normalized": item["normalized"],
                "proposed_owner_id": item["proposed_owner_id"],
                "action": "reject",
                "owner_id": None,
                "reason": reason or "rejected",
            }
        elif action == "assign":
            owner_id = dec.get("owner_id")
            if isinstance(owner_id, str) and owner_id in allowed_owner_ids:
                chosen_by_alias.setdefault(item["normalized"], set()).add(owner_id)
                resolved[item_id] = {
                    "item_id": item_id,
                    "alias": item["alias"],
                    "normalized": item["normalized"],
                    "proposed_owner_id": item["proposed_owner_id"],
                    "action": "assign",
                    "owner_id": owner_id,
                    "reason": reason or "assigned",
                }
            else:
                resolved[item_id] = {
                    "item_id": item_id,
                    "alias": item["alias"],
                    "normalized": item["normalized"],
                    "proposed_owner_id": item["proposed_owner_id"],
                    "action": "reject",
                    "owner_id": None,
                    "reason": f"invalid_owner_id:{owner_id}",
                }

    # Fail closed for any omitted item_id.
    for item in pending:
        if item["item_id"] not in resolved:
            resolved[item["item_id"]] = {
                "item_id": item["item_id"],
                "alias": item["alias"],
                "normalized": item["normalized"],
                "proposed_owner_id": item["proposed_owner_id"],
                "action": "reject",
                "owner_id": None,
                "reason": "unsubmitted" if submitted is None else "missing_item_decision",
            }

    # Enforce same-chunk alias uniqueness in code even if the Agent assigns two owners.
    final_decisions = []
    for item in pending:
        dec = resolved[item["item_id"]]
        if dec["action"] == "assign" and len(chosen_by_alias.get(item["normalized"], ())) > 1:
            dec = {**dec, "action": "reject", "owner_id": None, "reason": "conflicting_agent_owners"}
        final_decisions.append(dec)

    return {
        "termination": termination,
        "steps": step + 1,
        "tokens": tokens,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "tool_counts": dict(tool_counts),
        "tool_log": tool_log,
        "decisions": final_decisions,
    }


def apply_gate_only(pending: list[dict]) -> list[dict]:
    """Deterministic hard gate: accept only aliases with zero same-chunk/cross-chunk flags."""
    decisions = []
    for item in pending:
        if item["flags"]:
            decisions.append(
                {
                    "item_id": item["item_id"],
                    "alias": item["alias"],
                    "normalized": item["normalized"],
                    "proposed_owner_id": item["proposed_owner_id"],
                    "action": "reject",
                    "owner_id": None,
                    "reason": "gate_conflict:" + ",".join(item["flags"]),
                }
            )
        else:
            decisions.append(
                {
                    "item_id": item["item_id"],
                    "alias": item["alias"],
                    "normalized": item["normalized"],
                    "proposed_owner_id": item["proposed_owner_id"],
                    "action": "assign",
                    "owner_id": item["proposed_owner_id"],
                    "reason": "gate_no_conflict",
                }
            )
    return decisions


def audit_graph(graph: Graph, labels: dict[str, set[str]]) -> dict:
    """Inspect final entity splits, exact participant aliases, and offline conflict counts."""
    kinds = dict(graph.store.rows("SELECT kind, count(*) FROM nodes GROUP BY kind"))
    participant_nodes = {}
    alias_conflicts = 0
    alias_known = 0
    alias_other = 0
    for canonical in sorted(labels):
        rows = graph.store.rows(
            "SELECT id, name, content FROM nodes WHERE universe=? AND kind='entity' AND lower(name)=? ORDER BY id",
            REALITY,
            canonical,
        )
        entries = []
        for eid, name, content in rows:
            aliases = sorted(
                r[0] for r in graph.store.rows("SELECT name FROM aliases WHERE entity=?", eid)
            )
            for al in aliases:
                if al == canonical:
                    continue
                if any(al in other for other_name, other in labels.items() if other_name != canonical):
                    alias_conflicts += 1
                elif al in labels[canonical]:
                    alias_known += 1
                else:
                    alias_other += 1
            facts = graph.store.rows("SELECT count(*) FROM fact_entities WHERE entity=?", eid)[0][0]
            entries.append({"id": eid, "name": name, "facts": facts, "aliases": aliases, "description": content[:100]})
        participant_nodes[canonical] = entries
    return {
        "nodes": kinds,
        "summary": graph.graph_summary(),
        "participant_counts": {k: len(v) for k, v in participant_nodes.items()},
        "participant_nodes": participant_nodes,
        "offline_participant_alias_stats": {
            "known_non_canonical": alias_known,
            "cross_participant_conflicts": alias_conflicts,
            "other_unclassified_aliases": alias_other,
        },
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--mode", choices=("gate-only", "agent", "fresh-agent"), required=True)
    p.add_argument("--source-cache", type=Path, help="Extraction cache dir for gate-only/agent modes")
    p.add_argument("--data", type=Path, default=DEFAULT_DATA)
    p.add_argument("--sample", default="conv-26")
    p.add_argument("--chunk", type=int, default=1400)
    p.add_argument("--prev-tail-chars", type=int, default=400)
    p.add_argument("--context-entities", type=int, default=12)
    p.add_argument("--verify-scope", choices=("all-new", "conflict"), default="all-new")
    p.add_argument("--max-steps", type=int, default=4)
    p.add_argument("--no-participant-resolve", action="store_true")
    p.add_argument("--model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--base-url", default="https://www.moyu.cn/v1")
    p.add_argument("--window", type=int, default=50000)
    p.add_argument("--cap", type=int, default=2_000_000)
    p.add_argument("--known-alias", action="append", default=[], help="Offline diagnostics only")
    p.add_argument("--max-chunks", type=int, help="Optional limit for small smoke runs")
    args = p.parse_args()
    if args.mode in ("gate-only", "agent") and not args.source_cache:
        p.error(f"--source-cache is required for --mode {args.mode}")
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        run(args)


def run(args):
    if not os.environ.get("MCS_API_KEY"):
        raise SystemExit("MCS_API_KEY environment variable is required")
    raw = args.data.read_bytes()
    record = next(d for d in json.loads(raw) if d["sample_id"] == args.sample)
    labels = alias_map(record["conversation"], args.known_alias)
    layouts: dict[str, list[str]] = {}
    docs = list(sessions(record, speaker_identity=True, chunk_chars=args.chunk, layouts=layouts))
    session_texts = {doc_name: "".join(layouts[doc_name]) for doc_name, _, _ in docs}
    jobs = []
    for doc_name, _, _ in docs:
        pos = 0
        for idx, part in enumerate(layouts[doc_name]):
            jobs.append((doc_name, str(idx), part, pos))
            pos += len(part)
    if args.max_chunks:
        jobs = jobs[: args.max_chunks]

    config = dict(
        mode=args.mode,
        sample=args.sample,
        data_sha=hashlib.sha256(raw).hexdigest(),
        chunk=args.chunk,
        chunks=len(jobs),
        prev_tail_chars=args.prev_tail_chars,
        context_entities=args.context_entities,
        verify_scope=args.verify_scope,
        max_steps=args.max_steps,
        participant_resolve=not args.no_participant_resolve,
        source_cache=str(args.source_cache.resolve()) if args.source_cache else None,
        model=args.model,
        base_url=args.base_url,
        window=args.window,
        cap=args.cap,
        code=code_fingerprint(),
        runner=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    write(args.folder / "config.json", config)

    addendum = "" if args.no_participant_resolve else participant_resolve_prompt(record)
    model_args = SimpleNamespace(
        model=args.model, base_url=args.base_url, folder=args.folder, cap=args.cap, window=args.window
    )
    model = SpeakerIdentityModel(model_args, addendum) if addendum else CappedModel(model_args)
    meter = CachedMeter(Embedding(timeout=60))
    if meter.encode(["health"]).shape != (1, 1024):
        raise ValueError("Expected BGE-M3 embedding service")

    db_path = args.folder / "graph.db"
    if db_path.exists():
        raise ValueError(f"Output DB already exists: {db_path}; use a fresh folder")
    graph = Graph(
        str(db_path),
        llm=model,
        embedding=meter,
        budget=RequestBudget(window=args.window, strict=False, output=8192),
    )

    extract_cache_dir = args.folder / "extract_cache"
    if args.mode == "fresh-agent":
        extract_cache_dir.mkdir(parents=True, exist_ok=True)
    audit_path = args.folder / "decisions.jsonl"
    decision_counts: Counter[str] = Counter()
    agent_tool_counts: Counter[str] = Counter()
    verify_stats: Counter[str] = Counter()
    started = time.monotonic()

    try:
        prev_tail_by_doc: dict[str, str] = {}
        manifests: dict[str, tuple[str, str]] = {}
        for pos, (doc_name, chunk_idx, part, offset) in enumerate(jobs):
            prev_tail = prev_tail_by_doc.get(doc_name, "")
            # Drop the authoritative header line when capturing trailing lines from same session.
            body_lines = part.splitlines()[1:]
            next_tail = "\n".join(body_lines)[-args.prev_tail_chars :] if body_lines else ""

            if args.mode == "fresh-agent":
                known = recall_context_entities(graph, part, limit=args.context_entities)
                cpath = extract_cache_dir / f"{doc_name}-{chunk_idx}.json"
                data = extract_with_context(graph.writer, part, prev_tail, known, cpath)
            else:
                src = args.source_cache / cache_name(part)
                data = read(src)
                validate(part, data)

            sanitized, raw_aliases = strip_aliases(data)
            if doc_name not in manifests:
                with graph.lock:
                    manifests[doc_name] = provenance.manifest(
                        graph.store,
                        session_texts[doc_name],
                        doc_name,
                        REALITY,
                        None,
                        layouts[doc_name],
                    )
            original, doc_key = manifests[doc_name]
            result = graph.ingest(
                part,
                doc=doc_key,
                chunk=chunk_idx,
                location=(original, offset),
                data=sanitized,
            )
            refs = result["entities"]
            dropped, auto_approved, pending = collect_alias_candidates(
                part,
                sanitized["entities"],
                raw_aliases,
                refs,
                graph.store,
                verify_scope=args.verify_scope,
            )
            for d in dropped:
                decision_counts["dropped_" + d["reason"]] += 1

            decisions = []
            agent_run = None
            if pending:
                if args.mode == "gate-only":
                    decisions = apply_gate_only(pending)
                else:
                    verify_stats["agent_invocations"] += 1
                    verify_stats["pending_items"] += len(pending)
                    agent_run = verify_aliases_with_agent(
                        graph,
                        model,
                        part,
                        prev_tail,
                        doc_name,
                        chunk_idx,
                        pending,
                        refs,
                        max_steps=args.max_steps,
                    )
                    verify_stats["agent_tokens"] += agent_run["tokens"]
                    verify_stats["agent_steps"] += agent_run["steps"]
                    verify_stats["term_" + agent_run["termination"]] += 1
                    agent_tool_counts.update(agent_run["tool_counts"])
                    decisions = agent_run["decisions"]

            approved_writes = []
            for item in auto_approved:
                approved_writes.append((item["owner_id"], item["alias"]))
                decision_counts["auto_approved"] += 1
            for dec in decisions:
                if dec["action"] == "assign" and dec["owner_id"]:
                    approved_writes.append((dec["owner_id"], dec["alias"]))
                    if dec["owner_id"] == dec["proposed_owner_id"]:
                        decision_counts["assigned_same_owner"] += 1
                    else:
                        decision_counts["reassigned_owner"] += 1
                else:
                    decision_counts["rejected"] += 1
                    decision_counts["reject_" + dec["reason"].split(":", 1)[0]] += 1

            if approved_writes:
                with graph.store.write():
                    for owner_id, alias in approved_writes:
                        graph.store.aliases(REALITY, owner_id, [alias])

            prev_tail_by_doc[doc_name] = next_tail
            if dropped or pending:
                with audit_path.open("a", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            {
                                "doc": doc_name,
                                "chunk": chunk_idx,
                                "dropped": dropped,
                                "pending": pending,
                                "decisions": decisions,
                                "agent": (
                                    {k: v for k, v in agent_run.items() if k != "decisions"}
                                    if agent_run
                                    else None
                                ),
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            if (pos + 1) % 10 == 0 or pos + 1 == len(jobs):
                state = {
                    "mode": args.mode,
                    "completed": pos + 1,
                    "total": len(jobs),
                    "charged": model.counts["charged"],
                    "agent_invocations": verify_stats["agent_invocations"],
                }
                write(args.folder / "progress.json", state)
                print(state, flush=True)

        report = {
            "config": config,
            "seconds": round(time.monotonic() - started, 2),
            "usage": dict(model.counts),
            "decision_counts": dict(decision_counts),
            "verify_stats": dict(verify_stats),
            "agent_tool_counts": dict(agent_tool_counts),
            "graph_audit": audit_graph(graph, labels),
            "vector_errors": meter.errors,
        }
        write(args.folder / "report.json", report)
        print("Done:", json.dumps(report["graph_audit"]["offline_participant_alias_stats"]), flush=True)
        print("Participant counts:", report["graph_audit"]["participant_counts"], flush=True)
    finally:
        graph.shutdown()


if __name__ == "__main__":
    main()
