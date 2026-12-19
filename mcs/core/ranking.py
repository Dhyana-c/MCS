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
    """Rank documents containing observed nodes, with the model's sources first."""
    by_node = {}
    docs = {}
    for node, doc, text in items:
        by_node.setdefault(node, []).append(doc)
        slot = docs.setdefault(doc, dict(title=doc, texts=[], rank=len(docs)))
        slot["texts"].append(text)
    lexical = rank_documents(docs, query)
    selected = dict.fromkeys(doc for key in used for doc in by_node.get(key, ()))
    return lexical, list(dict.fromkeys([*selected, *lexical]))
