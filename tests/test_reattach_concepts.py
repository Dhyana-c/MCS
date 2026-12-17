"""_reattach_concepts 兜底匹配测试（locomo v13 v4-pro 空 content 事实 bug 根因）。

judge_relations LLM 引用 fact 时可能带上 _format_concepts 的 [事实] 展示前缀；
_reattach 旧版精确匹配失败 → 入库用 judge 的空 content ConceptDraft → 37/253 事实
节点 content 为空（坏数据）。修复：去 [事实] 前缀 + 归一化兜底匹配恢复原 content。
"""

from __future__ import annotations

from mcs.core.write_pipeline import _reattach_concepts
from mcs.entities.decisions import ConceptDraft, Decision
from mcs.entities.graph import CLASS_CONCEPT, CLASS_FACT


def _dec(name: str, node_class: str = CLASS_CONCEPT) -> Decision:
    """judge 给的 decision：只携带 name、content 空（judge.parse 不解析 content）。"""
    return Decision(
        action="create",
        concept=ConceptDraft(name=name, content="", node_class=node_class),
    )


def test_reattach_strips_fact_prefix():
    """judge 引用 fact 带 [事实] 展示前缀 → 去前缀匹配原 ConceptDraft（恢复 content）。

    v4-pro 37/255 fact decision 带 [事实] 前缀（_format_concepts 展示前缀泄漏），
    旧精确匹配失败 → 入库空 content。修复后去前缀归一化兜底命中。
    """
    extract = [
        ConceptDraft(
            name="Jessica ran a charity race for mental health",
            content="Jessica participated in a charity race",
            node_class=CLASS_FACT,
        ),
        ConceptDraft(name="Sarah", content="A participant", node_class=CLASS_CONCEPT),
    ]
    decisions = [
        _dec("[事实] Jessica ran a charity race for mental health", CLASS_FACT),
        _dec("Sarah", CLASS_CONCEPT),
    ]
    _reattach_concepts(decisions, extract)
    # fact 去前缀匹配上 → content 恢复、name 用 extract 原值（不带前缀）
    assert decisions[0].concept.content == "Jessica participated in a charity race"
    assert decisions[0].concept.name == "Jessica ran a charity race for mental health"
    # concept 精确匹配不受影响
    assert decisions[1].concept.content == "A participant"


def test_reattach_exact_match_preserved():
    """不带前缀的引用精确匹配（现有行为不破坏）。"""
    extract = [
        ConceptDraft(
            name="fact_sarah_went_to_group",
            content="Sarah went to the support group",
            node_class=CLASS_FACT,
        )
    ]
    decisions = [_dec("fact_sarah_went_to_group", CLASS_FACT)]
    _reattach_concepts(decisions, extract)
    assert decisions[0].concept.content == "Sarah went to the support group"


def test_reattach_case_insensitive_after_prefix_strip():
    """去前缀后大小写/空白差异仍能归一化匹配（judge 大小写不一致也兜得住）。"""
    extract = [
        ConceptDraft(name="Sarah moved from Norway", content="Sarah's home country is Norway", node_class=CLASS_FACT),
    ]
    decisions = [_dec("[事实]  sarah moved from norway", CLASS_FACT)]
    _reattach_concepts(decisions, extract)
    assert decisions[0].concept.content == "Sarah's home country is Norway"


def test_reattach_unmatched_keeps_judge_draft():
    """judge 引用了 extract 没有的概念（幻觉）→ 未匹配保持 name；fact 防御回填 content。

    concept 幻觉保持原样（concept content 不强制非空）；fact 幻觉防御用 name 回填
    content，避免空 content 事实节点入库（宪法：事实 content 含谓词语义）。
    """
    extract = [ConceptDraft(name="Sarah", content="A participant")]
    fact_dec = _dec("Ghost Fact", CLASS_FACT)
    concept_dec = _dec("Ghost Concept", CLASS_CONCEPT)
    _reattach_concepts([fact_dec, concept_dec], extract)
    # fact 幻觉：未匹配 → 防御用 name 回填 content（非空）
    assert fact_dec.concept.name == "Ghost Fact"
    assert fact_dec.concept.content == "Ghost Fact"
    # concept 幻觉：保持原样（content 空，concept 不强制）
    assert concept_dec.concept.name == "Ghost Concept"
    assert concept_dec.concept.content == ""
