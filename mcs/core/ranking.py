"""Lexical document ranking shared by source ordering, hints, and evidence reranking."""

from __future__ import annotations

import json
import math
import re
from collections import Counter

from mcs.utils.tokenizer import ChineseTokenizer

STOPWORDS = {
    "the",
    "a",
    "an",
    "of",
    "to",
    "in",
    "on",
    "for",
    "and",
    "or",
    "is",
    "are",
    "was",
    "were",
    "be",
    "by",
    "with",
    "as",
    "at",
    "that",
    "this",
    "it",
    "its",
    "from",
    "into",
    "what",
    "which",
    "who",
    "whom",
    "how",
    "when",
    "where",
    "do",
    "does",
    "did",
    "has",
    "have",
    "had",
    "?",
}


def _tokenize(text: str | None, tokenizer: ChineseTokenizer) -> set[str]:
    """小写、去停用词后的 token 集合。"""
    if not text:
        return set()
    return {
        tok.lower()
        for tok in tokenizer.tokenize(text)
        if tok and not tok.isspace() and tok.lower() not in STOPWORDS
    }


# 标题（doc_id）加权
_TITLE_WEIGHT = 2.0


def _score_doc(
    query_tokens: set[str], title: str, texts: list[str], tokenizer: ChineseTokenizer
) -> float:
    """文档级词法分 = (TITLE_WEIGHT·|q∩title| + |q∩body|) / |q|。"""
    if not query_tokens:
        return 0.0
    title_tokens = _tokenize(title, tokenizer)
    body_tokens = _tokenize(" ".join(texts), tokenizer)
    title_overlap = len(query_tokens & title_tokens)
    body_overlap = len(query_tokens & body_tokens)
    return (_TITLE_WEIGHT * title_overlap + body_overlap) / len(query_tokens)


def add_ranking(scores, keys):
    """Accumulate reciprocal ranks for lexical and vector seed retrieval."""
    for pos, key in enumerate(keys):
        scores[key] = scores.get(key, 0) + 1 / (60 + pos)


def rank_documents(docs, query, top_n=None, min_score=0.0):
    if not docs:
        return []
    tok = ChineseTokenizer()
    q = _tokenize(query, tok)
    scored = [
        (_score_doc(q, slot["title"], slot["texts"], tok), slot["rank"], doc_id)
        for doc_id, slot in docs.items()
    ]
    scored = [t for t in scored if t[0] >= min_score]
    scored.sort(key=lambda t: (-t[0], t[1]))
    result = [t[2] for t in scored]
    if top_n is not None and top_n >= 0:
        result = result[:top_n]
    return result


def combine_documents(items, query, used):
    """Rank by ``(universe, document)`` and expose legacy names at the boundary.

    Document names are not globally unique. Keeping the universe in every internal
    key prevents same-named sources from contributing text or citations to each
    other. The returned strings remain compatible with historical traces.
    """
    by_node = {}
    docs = {}
    for item in items:
        if len(item) == 3:  # Legacy plugin adapter has one implicit universe.
            node, doc, text = item
            universe = ""
        else:
            node, universe, doc, text = item
        key = (universe, doc)
        by_node.setdefault(node, []).append(key)
        slot = docs.setdefault(key, dict(title=doc, texts=[], rank=len(docs)))
        slot["texts"].append(text)
    lexical = rank_documents(docs, query)
    selected = dict.fromkeys(doc for key in used for doc in by_node.get(key, ()))

    def names(keys):
        return list(dict.fromkeys(doc for _, doc in keys))

    return names(lexical), names(dict.fromkeys([*selected, *lexical]))


def rank_source_hints(rows, query, focus, limit):
    """Select source handles from (handle, document, chunk, preview, rank) rows."""
    slots = {
        s: dict(title=doc.replace("-", " ").replace("_", " "), texts=[preview], rank=pos)
        for s, doc, chunk, preview, pos in rows
    }
    ranked = rank_documents(slots, query + " " + focus, min_score=0.00001)
    order = {s: i for i, s in enumerate(ranked)}
    return [
        dict(source=s, document=doc, chunk=chunk, preview=preview)
        for s, doc, chunk, preview, _ in sorted(rows, key=lambda row: order.get(row[0], len(rows)))
        if s in order
    ][:limit]


def rerank_evidence(query, candidates, cited, chunks):
    """Keep actual source citations first, then BM25 over the candidate documents.

    No extra documents are retrieved. The incoming order breaks ties and fills
    missing text. Limit work on broad searches and very large source files.
    """

    def terms(text):
        return (
            t for t in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower()) if t not in STOPWORDS
        )

    names = list(dict.fromkeys(candidates))
    head = names[:256]
    selected = [doc for doc in cited if doc in names]
    words = set(terms(query))
    if len(head) < 2 or not words:
        return list(dict.fromkeys([*selected, *names]))
    lengths = {}
    counts = {}
    df = Counter()
    for name in head:
        freq = Counter()
        remaining = 65536
        for text in chunks(name):
            if text:
                freq.update(terms(text[:remaining]))
                remaining -= len(text)
                if remaining <= 0:
                    break
        lengths[name] = freq.total()
        counts[name] = {t: freq[t] for t in words if t in freq}
        df.update(counts[name].keys())
    avg = sum(lengths.values()) / len(head) or 1
    idf = {t: math.log((len(head) + 1) / (n + 0.5)) for t, n in df.items()}

    def score(name):
        k = 1.2 * (0.25 + 0.75 * lengths[name] / avg)
        return math.fsum(idf[t] * f * 2.2 / (f + k) for t, f in counts[name].items())

    return list(dict.fromkeys([*selected, *sorted(head, key=score, reverse=True), *names[256:]]))


def rerank_complementary(
    query: str,
    candidates: list,
    text_of,
    *,
    top_k: int | None = None,
    coverage_weight: float = 0.6,
    redundancy_penalty: float = 0.35,
) -> list:
    """Greedily rank candidates by BM25 relevance plus uncovered query-term gain.

    Balances anchor relevance with multi-hop complementarity: once the first
    passage covers part of the query, later slots reward passages covering the
    remaining IDF-weighted query terms and penalize high lexical overlap with
    already-selected passages.
    """

    def terms(text: str) -> list[str]:
        if not text:
            return []
        return [
            t
            for t in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower())
            if t not in STOPWORDS
        ]

    items = list(candidates)
    n = len(items)
    if n < 2:
        return items[:top_k] if top_k is not None else items
    head_n = min(n, 256)
    head = items[:head_n]
    q_terms = set(terms(query))
    if not q_terms:
        return items[:top_k] if top_k is not None else items
    k = head_n if top_k is None else max(0, min(int(top_k), head_n))
    if k == 0:
        return []

    lengths: list[int] = []
    q_counts: list[dict[str, int]] = []
    term_sets: list[set[str]] = []
    df = Counter()
    for item in head:
        raw = text_of(item) or ""
        toks = terms(raw[:65536])
        freq = Counter(toks)
        lengths.append(freq.total())
        matched = {t: freq[t] for t in q_terms if t in freq}
        q_counts.append(matched)
        term_sets.append(set(freq.keys()))
        df.update(matched.keys())

    avg_len = (sum(lengths) / head_n) or 1.0
    idf = {t: math.log((head_n + 1.0) / (df[t] + 0.5)) for t in df}
    idf_total = math.fsum(idf.values()) or 1.0
    raw_scores: list[float] = []
    for i in range(head_n):
        norm = 1.2 * (0.25 + 0.75 * lengths[i] / avg_len)
        raw_scores.append(
            math.fsum(idf[t] * f * 2.2 / (f + norm) for t, f in q_counts[i].items())
        )
    max_bm25 = max(raw_scores) if raw_scores else 0.0
    norm_bm25 = [s / max_bm25 if max_bm25 > 0 else 0.0 for s in raw_scores]

    remaining = list(range(head_n))
    selected_idxs: list[int] = []
    covered: set[str] = set()
    w_cov = max(0.0, min(1.0, float(coverage_weight)))
    w_red = max(0.0, float(redundancy_penalty))

    for _ in range(k):
        best_i = -1
        best_val = -1e9
        for i in remaining:
            new_q = q_counts[i].keys() - covered
            cov_gain = math.fsum(idf[t] for t in new_q) / idf_total if new_q else 0.0
            max_sim = 0.0
            if selected_idxs and w_red > 0.0 and term_sets[i]:
                ti = term_sets[i]
                for s in selected_idxs:
                    ts = term_sets[s]
                    if ts:
                        inter = len(ti & ts)
                        if inter:
                            sim = inter / (len(ti) + len(ts) - inter)
                            if sim > max_sim:
                                max_sim = sim
            val = (1.0 - w_cov) * norm_bm25[i] + w_cov * cov_gain - w_red * max_sim
            if val > best_val + 1e-12:
                best_val = val
                best_i = i
        selected_idxs.append(best_i)
        remaining.remove(best_i)
        covered.update(q_counts[best_i].keys())

    ordered = [head[i] for i in selected_idxs]
    if top_k is None:
        ordered.extend(head[i] for i in remaining)
        ordered.extend(items[head_n:])
    elif len(ordered) < top_k:
        ordered.extend(items[head_n : head_n + (top_k - len(ordered))])
    return ordered


def rerank_graph_sources(rows, query, candidates, observed, cited):
    """Resolve source IDs without merging same-named documents across universes."""
    origins = {}
    by_source = {}
    for source, universe, doc in rows(
        """
        SELECT DISTINCT d.id,d.universe,d.doc
        FROM json_each(?) i LEFT JOIN evidence e ON e.obj=i.value
        JOIN documents d ON d.id=coalesce(e.source,i.value)
        ORDER BY d.universe,d.doc,d.id""",
        json.dumps(list(observed)),
    ):
        origins.setdefault(doc, set()).add(universe)
        by_source[source] = (universe, doc)

    # A legacy candidate contains only its display name. Expand it to all observed
    # universes, score those sources independently, then collapse names only when
    # constructing the backwards-compatible result.
    identities = []
    for doc in candidates:
        universes = origins.get(doc)
        identities.extend((universe, doc) for universe in sorted(universes or {None}))

    def chunks(identity):
        universe, doc = identity
        if universe is not None:
            for row in rows(
                """SELECT substr(body,1,65536) FROM documents
                    WHERE universe=? AND doc=? ORDER BY chunk LIMIT 64""",
                universe,
                doc,
            ):
                yield row[0]

    cited_ids = [by_source.get(s.get("source")) for s in cited]
    ranked = rerank_evidence(query, identities, cited_ids, chunks)
    by_identity = {identity: identity[1] for identity in identities}
    result = list(dict.fromkeys(by_identity[key] for key in ranked))
    if len(result) != len(candidates) or set(result) != set(candidates):
        raise ValueError("Candidate set changed")
    return result


def rank_observations(rerank, query, candidates, observations, used_refs):
    """Only original read results can pin a document. Search results supply candidates."""
    observed = dict.fromkeys(k for rec in observations.values() for k in rec["ids"])
    spans = [
        span
        for ref in used_refs
        if (rec := observations.get(ref)) and rec["tool"] == "read_source"
        for span in rec["spans"]
    ]
    return rerank(query, candidates, observed, spans)
