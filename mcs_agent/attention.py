"""Per-query evidence selection. Never modifies the graph or source text."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from mcs_agent.trace import ContextEvent

IDS = re.compile(r"^(?:\d+\. )?\[id:([^\]\s]+)\]", re.M)
EXCEPTION = re.compile(
    r"否认|撤销|例外|取消|冲突|但|并非|不再|未曾|\b(?:except|never|not|cancelled)\b", re.I
)


def terms(text):
    """Cheap lexical relevance for Chinese and space-delimited identifiers."""
    words = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text.lower())
    return {
        key
        for word in words
        for key in (
            [word]
            if word.isascii() or len(word) < 2
            else [word[i : i + 2] for i in range(len(word) - 1)]
        )
    }


def _source_priority(text, keywords):
    hits = len(terms(text) & keywords)
    qualified = bool(EXCEPTION.search(text))
    # Break a near tie in favor of a relevant qualification. A completely
    # unrelated exception must never overtake a literal question match.
    return hits + int(qualified and hits > 0), qualified


def excerpt(text, keywords, limit=140, *, relevance_first=False, prefer_qualified=False):
    """An extract, never a generated assertion. Prefer qualifications and query terms."""
    if len(text) <= limit:
        return text
    # Bound ranking work even for large documents; split both CJK and Latin sentences.
    spans = [s for s in re.split(r"(?<=[。！？.!?\n])\s*", text[:16000]) if s]
    if not spans:
        return text[:limit] + "…"
    def priority(sentence):
        if prefer_qualified:
            return _source_priority(sentence, keywords)
        qualified = bool(EXCEPTION.search(sentence))
        hits = len(terms(sentence) & keywords)
        return (hits, qualified) if relevance_first else (qualified, hits)

    best = max(spans, key=priority)
    start = text.find(best)
    if len(best) > limit and (match := EXCEPTION.search(best)):
        start += max(0, match.start() - limit // 3)
    return (
        ("…" if start else "")
        + text[start : start + limit]
        + ("…" if start + limit < len(text) else "")
    )


def source_excerpt(body, keywords, limit, units=(), *, prefer_qualified=True):
    """Choose a literal extract within one catalog unit, with separate attribution."""
    choices = []
    for unit in units:
        text = body[unit.start : unit.end]
        if text.strip():
            choices.append((text, unit))
    if not choices or (len(body) <= limit and len(choices) > 1):
        choices = [(body, None)]

    def candidate(pair):
        text, unit = pair
        quote = excerpt(text, keywords, limit, relevance_first=True, prefer_qualified=prefer_qualified)
        # Unpunctuated logs may have the only hit beyond the clipped prefix.
        if keywords and keywords.isdisjoint(terms(quote)) and terms(text) & keywords:
            windows = (text[i : i + limit] for i in range(0, len(text), max(1, limit // 2)))
            best = max(windows, key=lambda w: len(terms(w) & keywords))
            quote = f"…{best}…"
        return _source_priority(quote, keywords), quote, unit

    _, quote, unit = max(map(candidate, choices), key=lambda item: item[0])
    meta = {}
    if unit:
        if unit.role:
            meta["speaker"] = unit.role[:80]
        if unit.seq_id is not None:
            meta["turn"] = unit.seq_id
        if unit.anchor_time:
            meta["time"] = unit.anchor_time[:64]
    return quote, meta


def compact_frame(frame: dict | None) -> str:
    """Compact display string for a context frame inside Attention/projection."""
    if not frame:
        return ""
    t_mode = frame.get("time_mode") or "unknown"
    t_val = frame.get("time_value")
    p_mode = frame.get("place_mode") or "unknown"
    p_val = frame.get("place_value")
    depth = int(frame.get("depth") or 0)
    if t_mode == "unknown" and p_mode == "unknown" and depth == 0:
        return ""
    parts = []
    if depth > 0:
        parts.append(f"d={depth}")
    doc = frame.get("doc")
    seq = frame.get("seq")
    if doc:
        label = f"{doc}#{seq}" if seq is not None else str(doc)
        parts.append(label[:32])
    parts.append(f"time={t_mode}({t_val})" if t_val and t_mode != "unknown" else "time=unknown")
    parts.append(f"place={p_mode}({p_val})" if p_val and p_mode != "unknown" else "place=unknown")
    return " ".join(parts)


@dataclass
class Attention:
    question: str = ""
    seen: set[tuple] = field(default_factory=set)
    samples: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    highlights: dict[str, str] = field(default_factory=dict)
    # Keep at most one representative per focus in the working summary.
    anchors: dict[str, str] = field(default_factory=dict)
    pending: dict[str, None] = field(default_factory=dict)
    reviewed: set[str] = field(default_factory=set)
    pages: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    frame_stack: list[dict] = field(default_factory=list)
    focus_frames: dict[str, list[dict]] = field(default_factory=dict)
    source_frames: dict[str, dict] = field(default_factory=dict)
    total_docs: int = 0
    docs_seen: dict[int, str] = field(default_factory=dict)
    docs_scanned: dict[int, str] = field(default_factory=dict)
    docs_discovered: dict[int, str] = field(default_factory=dict)
    read_doc_seqs: dict[int, int] = field(default_factory=dict)
    source_docs_map: dict[str, int] = field(default_factory=dict)
    segments_seen: set[str] = field(default_factory=set)
    seen_segment_keys: set[str] = field(default_factory=set)
    ref_states: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        self.keywords = terms(self.question)

    def sample(self, text):
        """Deduplicate whole event blocks in the view, including multiline content."""
        markers = list(IDS.finditer(text))
        if not markers:
            return text
        parts = [text[: markers[0].start()]]
        for i, marker in enumerate(markers):
            key = marker[1]
            if key not in self.samples:
                end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
                parts.append(text[marker.start() : end])
                self.samples.add(key)
        return "".join(parts) if len(parts) > 1 else "(no new events in this sample)"

    def observe(self, name, args, ref, record, events):
        result = record.text
        if result.startswith("[error]") or result.strip().split("\n")[-1] in {"(none)", ""}:
            return False
        ids = IDS.findall(result)
        if name in {"search", "associate", "events_for", "timeline", "recall"} and ids:
            keys = {(name, node) for node in ids}
        elif name == "restore" and "group" in args:
            keys = {(name, args.get("ref"), "group", args["group"])}
        elif name == "restore":
            # Directory size changes on every call and does not indicate progress.
            ref_id = args.get("ref")
            offset = max(0, int(args.get("offset", 0)))
            keys = {(name, ref_id, offset)}
            if ref_id:
                # Changing an offset inside an already returned page is not progress.
                end = offset + len(result.partition("\n")[2])
                covered = self.pages.setdefault(ref_id, [])
                if any(a <= offset and end <= b for a, b in covered):
                    keys.clear()
                else:
                    covered.append((offset, end))
                if offset == 0:
                    self.reviewed.add(ref_id)
        else:
            keys = {(name, result)}
        fresh = bool(keys - self.seen)
        self.seen.update(keys)
        if not fresh:
            events.append(ContextEvent("duplicate_evidence", detail=ref))
        if name == "restore":
            return fresh
        if name == "read_source":
            if fresh:
                self.reviewed.clear()
                self.sources.add(ref)
            events.append(ContextEvent("source", detail=f"{ref} {args.get('node_id', '')}"))
        if fresh or record.focus not in self.anchors:
            view = record.preview()
            self.highlights[ref] = excerpt(view, self.keywords | terms(record.focus))
            previous = self.anchors.get(record.focus)
            if name == "read_source" or not previous or previous not in self.sources:
                self.anchors.pop(record.focus, None)
                self.anchors[record.focus] = ref
        return fresh

    def switch_focus(self, focus: str, previous: str | None = None) -> None:
        """Save current coordinate frame stack under ``previous`` and restore ``focus``."""
        if previous is not None:
            self.focus_frames[previous] = [dict(f) for f in self.frame_stack]
        restored = self.focus_frames.get(focus)
        self.frame_stack = [dict(f) for f in restored] if restored else []

    def apply_frame(self, focus: str, ref: str, frame: dict, *, activate: bool = True) -> None:
        """Attach a source frame to ``ref`` and optionally push/switch it on the stack."""
        tag = compact_frame(frame)
        if not tag:
            return
        entry = dict(frame)
        self.source_frames[ref] = entry
        if not activate:
            return
        depth = int(entry.get("depth") or 0)
        if depth > 0:
            if self.frame_stack and self.frame_stack[-1].get("source") == entry.get("source"):
                self.frame_stack[-1] = entry
            else:
                self.frame_stack.append(entry)
                if len(self.frame_stack) > 4:
                    self.frame_stack = self.frame_stack[-4:]
        else:
            # Returning to a mainline chunk pops any nested flashback frames.
            while self.frame_stack and int(self.frame_stack[-1].get("depth") or 0) > 0:
                self.frame_stack.pop()
            if not self.frame_stack:
                self.frame_stack.append(entry)
            elif self.frame_stack[-1].get("doc") == entry.get("doc"):
                self.frame_stack[-1] = entry
            else:
                self.frame_stack = [*self.frame_stack[-2:], entry]
        self.focus_frames[focus] = [dict(f) for f in self.frame_stack]

    def pop_frame(self, focus: str) -> dict | None:
        """Pop the top coordinate frame for ``focus`` and return it."""
        if not self.frame_stack:
            return None
        popped = self.frame_stack.pop()
        self.focus_frames[focus] = [dict(f) for f in self.frame_stack]
        return popped

    def record_doc_meta(
        self,
        ref: str,
        meta_by_source: dict[str, dict],
        *,
        is_read: bool = False,
        is_scanned: bool = False,
        is_discovered: bool = False,
    ) -> bool:
        """Track document/session stage progression: discovered < scanned < read."""
        gained = False
        for sid, meta in meta_by_source.items():
            total = int(meta.get("total_docs") or 0)
            if total > self.total_docs:
                self.total_docs = total
            doc_seq = meta.get("doc_seq")
            if doc_seq is not None:
                seq_i = int(doc_seq)
                self.source_docs_map.setdefault(ref, seq_i)
                doc_name = str(meta.get("doc") or seq_i)
                if is_read:
                    if seq_i not in self.docs_seen:
                        gained = True
                    self.docs_seen[seq_i] = doc_name
                    self.docs_scanned[seq_i] = doc_name
                    self.docs_discovered[seq_i] = doc_name
                    self.read_doc_seqs[seq_i] = self.read_doc_seqs.get(seq_i, 0) + 1
                elif is_scanned:
                    if seq_i not in self.docs_scanned:
                        gained = True
                    self.docs_scanned[seq_i] = doc_name
                    self.docs_discovered[seq_i] = doc_name
                elif is_discovered:
                    self.docs_discovered.setdefault(seq_i, doc_name)
            if is_read and sid not in self.segments_seen:
                self.segments_seen.add(sid)
                gained = True
        if is_read:
            self.mark_ref_state(ref, "read")
        elif is_scanned:
            self.mark_ref_state(ref, "scanned")
        elif is_discovered:
            self.mark_ref_state(ref, "discovered")
        return gained

    def mark_ref_state(self, ref: str, state: str) -> None:
        """Monotonically promote a reference's knowledge state."""
        order = {
            "discovered": 1,
            "scanned": 2,
            "read": 3,
            "presented": 4,
            "verified": 5,
            "consolidated": 6,
        }
        cur = self.ref_states.get(ref)
        if cur is None or order.get(state, 0) >= order.get(cur, 0):
            self.ref_states[ref] = state

    def coverage_summary(self) -> dict | None:
        """Compact summary of discovered, scanned, read, and unseen document stages."""
        if self.total_docs <= 0:
            return None
        read_list = sorted(self.docs_seen)
        scanned_only = sorted(set(self.docs_scanned) - set(self.docs_seen))
        discovered_only = sorted(
            set(self.docs_discovered) - set(self.docs_scanned) - set(self.docs_seen)
        )
        touched = set(self.docs_seen) | set(self.docs_scanned)
        unseen = [i for i in range(1, self.total_docs + 1) if i not in touched]
        out: dict = {"docs_read": read_list, "docs_total": self.total_docs}
        if scanned_only:
            out["docs_scanned"] = scanned_only
        if discovered_only:
            out["docs_discovered"] = discovered_only
        if unseen:
            out["docs_unseen"] = unseen[:8]
            out["docs_unseen_count"] = len(unseen)
        if self.segments_seen:
            out["read_chunks"] = len(self.segments_seen)
        presented = sum(1 for v in self.ref_states.values() if v == "presented")
        if presented:
            out["presented_refs"] = presented
        verified = sum(1 for v in self.ref_states.values() if v == "verified")
        if verified:
            out["verified_refs"] = verified
        consolidated = sum(1 for v in self.ref_states.values() if v == "consolidated")
        if consolidated:
            out["consolidated_refs"] = consolidated
        return out

    def frame_summary(self) -> dict | None:
        """Compact active coordinate frame + enclosing stack for ``project()``."""
        if not self.frame_stack:
            return None
        summary: dict = {
            "active": compact_frame(self.frame_stack[-1]),
            "depth": len(self.frame_stack),
        }
        if len(self.frame_stack) > 1:
            summary["stack"] = [compact_frame(f) for f in self.frame_stack[:-1]]
        return summary

    def priority(self, ref, focus, keep):
        snippet = self.highlights.get(ref, "")
        return (
            ref in keep,
            self.anchors.get(focus) == ref,
            bool(EXCEPTION.search(snippet)),
            min(5, len(terms(snippet) & (self.keywords | terms(focus)))),
            int(ref[1:]),
        )
