"""Source aggregation and lexical document ranking shared by both storage layouts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcs.utils.tokenizer import ChineseTokenizer

_STOPWORDS = {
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
        if tok and not tok.isspace() and tok.lower() not in _STOPWORDS
    }


if TYPE_CHECKING:
    from mcs.entities.graph import Node


# 标题（doc_id）加权，与 LexicalScorer.NAME_WEIGHT 保持一致
_TITLE_WEIGHT = 2.0


def _source_doc_ids(node: Any) -> list[str]:
    """取一个节点的来源文档 id 列表（兼容 Source 对象与 dict）。"""
    sources = (getattr(node, "extensions", {}) or {}).get("source_tracking", {}).get("sources", [])
    out: list[str] = []
    for s in sources:
        if hasattr(s, "doc_id"):
            doc = s.doc_id
        elif isinstance(s, dict):
            doc = s.get("doc_id")
        else:
            doc = None
        if doc:
            out.append(doc)
    return out


def _node_text(node: Any) -> str:
    """节点的可打分文本：name + content + statements。"""
    parts = [getattr(node, "name", "") or "", getattr(node, "content", "") or ""]
    stmts = (getattr(node, "extensions", {}) or {}).get("statements", {}).get("items", [])
    parts.extend(s for s in stmts if isinstance(s, str))
    return " ".join(p for p in parts if p)


def aggregate_docs(nodes: list[Node]) -> dict[str, dict]:
    """把召回节点按 `doc_id` 反向聚合。

    返回 ``doc_id -> {"title": doc_id, "texts": [节点文本...], "rank": 首次出现序}``。
    ``rank`` 用于同分时保持原 ``retrieved_docs`` 的稳定顺序。
    """
    docs: dict[str, dict] = {}
    for i, node in enumerate(nodes):
        text = _node_text(node)
        for doc in _source_doc_ids(node):
            slot = docs.setdefault(doc, {"title": doc, "texts": [], "rank": i})
            if text:
                slot["texts"].append(text)
    return docs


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


def doc_rerank(
    nodes: list[Node],
    query: str,
    top_n: int | None = None,
    min_score: float = 0.0,
) -> list[str]:
    """对召回节点映射的候选文档按 query 文档级相关性重排，返回**文档 id 列表**。

    - 空召回 / 无 `doc_id` → 返回 ``[]``（不报错）。
    - ``min_score`` 过滤低相关（默认 0.0 不误杀）；``top_n`` 截断（默认 None 不截断）。
    - 同分按首次出现序稳定排序（退化为原 `retrieved_docs` 顺序）。
    """
    if not nodes:
        return []
    docs = aggregate_docs(nodes)
    return rank_documents(docs, query, top_n, min_score)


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
    import math
    import re
    from collections import Counter

    def terms(text):
        return (
            t for t in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower()) if t not in _STOPWORDS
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


def rerank_graph_sources(rows, query, candidates, observed, cited):
    """Resolve source IDs without merging same-named documents across universes."""
    import json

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
