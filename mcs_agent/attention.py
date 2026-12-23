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


def excerpt(text, keywords, limit=140):
    """An extract, never a generated assertion. Prefer qualifications and query terms."""
    if len(text) <= limit:
        return text
    # Bound ranking work even for large documents.
    spans = re.split(r"(?<=[。！？\n])", text[:16000])
    best = max(spans, key=lambda s: (bool(EXCEPTION.search(s)), len(terms(s) & keywords)))
    start = text.find(best)
    if len(best) > limit and (match := EXCEPTION.search(best)):
        start += max(0, match.start() - limit // 3)
    return (
        ("…" if start else "")
        + text[start : start + limit]
        + ("…" if start + limit < len(text) else "")
    )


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

    def priority(self, ref, focus, keep):
        snippet = self.highlights.get(ref, "")
        return (
            ref in keep,
            self.anchors.get(focus) == ref,
            bool(EXCEPTION.search(snippet)),
            min(5, len(terms(snippet) & (self.keywords | terms(focus)))),
            int(ref[1:]),
        )
