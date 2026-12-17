"""``QueryEngine._traverse`` 图遍历原语测试（lightweight-query capability）。

读查询编排（``query()``）退役后，``_traverse`` 作为写管线关联定位 + agent 导航复用的
图遍历原语保留（见 openspec change ``retire-framework-query-pipeline``）。本文件**直接**
调 ``engine._traverse(...)``（不经已删除的 ``query()``），覆盖存活机制：

- BFS + ``visited`` 防环
- 安全阀（``max_rounds`` / ``max_accumulated_nodes``）
- 双角色路由（frontier / accumulated 解耦、结果/探索/两者、未选中不入 visited）
- read-repair 同名合并

select 输出经 MockLLM callable 注入（按节点 id 选编号），与 view_nodes 结构解耦。
"""

from __future__ import annotations

import re

from conftest import make_query_engine

from mcs.core.query_engine import QueryContext
from mcs.entities.graph import Node
from mcs.stores.in_memory import InMemoryStore


def _select(result_ids=(), frontier_ids=()):
    """callable：从 view_nodes 按 id 选编号、分 result/frontier 两角色。"""
    def _fn(nodes_in, _free_args):
        idx = {n.id: i for i, n in enumerate(nodes_in, 1) if n is not None}
        return {
            "result": [idx[i] for i in result_ids if i in idx],
            "frontier": [idx[i] for i in frontier_ids if i in idx],
        }
    return _fn


def _cycle_graph():
    """A —关联— B —关联— C —关联— A（环）。"""
    g = InMemoryStore()
    for nid in ("a", "b", "c"):
        g.add_node(Node(id=nid, name=nid, content=nid))
    g.add_edge("a", "b")
    g.add_edge("b", "c")
    g.add_edge("c", "a")
    return g


# === BFS + visited ===


def test_traverse_empty_seeds_returns_empty(seeded_graph, mock_llm):
    engine = make_query_engine(seeded_graph, mock_llm)
    accumulated, edges = engine._traverse([], "x", QueryContext())
    assert accumulated == []
    assert edges == []


def test_traverse_bfs_cycle_terminates(mock_llm):
    """有环图 A→B→C→A：visited 防死循环，三节点各处理至多一次、全部到达。"""
    g = _cycle_graph()
    mock_llm.set_response("select_facts_write", _select(["a", "b", "c"], ["a", "b", "c"]))
    engine = make_query_engine(g, mock_llm)
    accumulated, _ = engine._traverse([g.get_node("a")], "cycle", QueryContext())
    assert {n.id for n in accumulated} == {"a", "b", "c"}  # 全到达、无重复


# === 安全阀 ===


def test_traverse_max_rounds_caps_depth(seeded_graph, mock_llm):
    """max_rounds=1：首轮（dl → nn）后终止，nn 的下钻 cnn 不可达。

    seeded_graph: dl — nn — cnn（cnn 在 nn 下钻侧）。首轮 dl 的视图暴露 dl/nn/ml，
    选 dl+nn 为 result；max_rounds=1 使第 2 轮（nn→cnn）不执行 → cnn 不进 accumulated。
    """
    mock_llm.set_response("select_facts_write", _select(["dl", "nn"], ["nn"]))
    engine = make_query_engine(seeded_graph, mock_llm, max_rounds=1)
    accumulated, _ = engine._traverse([seeded_graph.get_node("dl")], "x", QueryContext())
    ids = {n.id for n in accumulated}
    assert "cnn" not in ids  # 深度截断：cnn（2 跳外）未被扩展


def test_traverse_max_accumulated_nodes_caps(mock_llm):
    """max_accumulated_nodes=1：accumulated 达 1 即终止。"""
    g = _cycle_graph()
    mock_llm.set_response("select_facts_write", _select(["a", "b", "c"], ["a", "b", "c"]))
    engine = make_query_engine(g, mock_llm, max_accumulated_nodes=1)
    accumulated, _ = engine._traverse([g.get_node("a")], "x", QueryContext())
    assert len(accumulated) <= 1


# === 双角色路由（frontier / accumulated 解耦）===


def test_traverse_result_role_to_accumulated(seeded_graph, mock_llm):
    """标 `结果` 的节点进 accumulated（返回集）。"""
    mock_llm.set_response("select_facts_write", _select(["dl"]))
    engine = make_query_engine(seeded_graph, mock_llm, max_rounds=1)
    accumulated, _ = engine._traverse([seeded_graph.get_node("dl")], "x", QueryContext())
    assert {n.id for n in accumulated} == {"dl"}


def test_traverse_explore_role_not_in_return(seeded_graph, mock_llm):
    """仅标 `探索`（frontier）的节点 MUST NOT 进返回集（accumulated）。"""
    mock_llm.set_response("select_facts_write", _select([], ["dl"]))
    engine = make_query_engine(seeded_graph, mock_llm, max_rounds=2)
    accumulated, _ = engine._traverse([seeded_graph.get_node("dl")], "x", QueryContext())
    assert accumulated == []  # dl 仅探索、未进 accumulated


def test_traverse_seed_not_selected_returns_empty(seeded_graph, mock_llm):
    """种子未被任何角色选中 → accumulated 为空。"""
    mock_llm.set_response("select_facts_write", {"result": [], "frontier": []})
    engine = make_query_engine(seeded_graph, mock_llm, max_rounds=2)
    accumulated, _ = engine._traverse([seeded_graph.get_node("dl")], "x", QueryContext())
    assert accumulated == []


def test_traverse_both_roles_in_accumulated(seeded_graph, mock_llm):
    """同时标 `结果`+`探索`（两者）→ 进 accumulated（且随 frontier，但返回集只看 accumulated）。"""
    mock_llm.set_response("select_facts_write", _select(["dl"], ["dl"]))
    engine = make_query_engine(seeded_graph, mock_llm, max_rounds=1)
    accumulated, _ = engine._traverse([seeded_graph.get_node("dl")], "x", QueryContext())
    assert {n.id for n in accumulated} == {"dl"}


# === read-repair（同名合并）===


def test_traverse_read_repair_merges_same_name(mock_llm):
    """同 (name, universe) 的两节点经关联边相邻时：read-repair 把后遇者合并入先到者。

    x1 —关联— x2，同名"同义"、同 universe。select 把二者都标 result：x1（先到、种子）
    入 accumulated；x2 同名 → _try_read_repair 合并到 x1（不重复进 accumulated、并入别名/content）。
    """
    g = InMemoryStore()
    g.add_node(Node(id="x1", name="同义", content="内容A", universe="__reality__"))
    g.add_node(Node(id="x2", name="同义", content="内容B", universe="__reality__"))
    g.add_edge("x1", "x2")
    mock_llm.set_response("select_facts_write", _select(["x1", "x2"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1)
    accumulated, _ = engine._traverse([g.get_node("x1")], "x", QueryContext())
    ids = [n.id for n in accumulated]
    assert "x1" in ids
    assert "x2" not in ids  # x2 并入 x1（read-repair）



# === B2：批量打包 token 去重共享邻居 ===
# 修前 bug：打包循环用 per-center 全量 est 累加 cur_tok，跨 center 共享邻居 X 的 token
# 被重复计入 → 估算虚高、过早切批。修后：X 仅计一次，与实际 LLM 调用（merged_seen
# 去重）同口径（铁律一）。spec token-budget-traverse「批量打包 token 估算去重」。


def _count_select_calls(mock_llm) -> int:
    """统计 select_facts_write LLM 调用次数（每个 batch = 一次调用）。"""
    return sum(1 for c in mock_llm.call_log if c["purpose"] == "select_facts_write")


def _first_edge(g, source_id, target_id):
    for e in g.get_all_edges():
        if e.source_id == source_id and e.target_id == target_id:
            return e
    raise AssertionError(f"no edge {source_id}->{target_id}")


def test_b2_shared_neighbor_critical_budget_one_batch(mock_llm):
    """临界 active_budget：双倍计 X 会切批、单次计不切批 → 修复后正确合并。

    A、B 各连共享邻居 X（无独有成员，无下钻）：
      - 修后合并视图 token = A + B + X + (A-X) + (B-X)  [X 仅一次]
      - 旧 bug 双计 token   = 上式 + X                  [X 两次]
    T 卡在两者之间 → 修复后一批（一次调用）、旧 bug 会切两批（两次调用）。
    """
    from mcs.core.token_budget import TokenBudget

    g = InMemoryStore()
    g.add_node(Node(id="A", name="中心A", content="AAA中心A的内容", universe="__reality__"))
    g.add_node(Node(id="B", name="中心B", content="BBB中心B的内容", universe="__reality__"))
    g.add_node(Node(id="X", name="共享邻居", content="共享邻居X的内容xyz", universe="__reality__"))
    g.add_edge("A", "X")
    g.add_edge("B", "X")

    tb = TokenBudget(8000)
    node_map = {nid: g.get_node(nid) for nid in ("A", "B", "X")}
    est = lambda nid: tb.estimate_node(g.get_node(nid))
    edge_tok = tb.estimate_relation_edge(_first_edge(g, "A", "X"), node_map)
    # 修后合并视图（X 单计）
    single_count = est("A") + est("B") + est("X") + edge_tok + edge_tok
    # 旧 bug 双计（X 多算一次）
    double_count = single_count + est("X")
    budget = single_count + (double_count - single_count) // 2  # 卡在两者之间
    assert single_count <= budget < double_count  # 前置：临界点有效

    mock_llm.set_response("select_facts_write", _select(["A", "B", "X"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=budget)
    engine._traverse([g.get_node("A"), g.get_node("B")], "x", QueryContext())
    # 修复后：X 单计 → 不超 T → 合一批、一次调用
    assert _count_select_calls(mock_llm) == 1


def test_b2_partial_shared_merged_view_sent(mock_llm):
    """两 center 部分共享 X → T 足够大时合并视图（X 仅一次）一次发出。

    A 视图=[A, X, A_only]，B 视图=[B, X, B_only]；合并=[A,B,X,A_only,B_only]。
    断言：一次 LLM 调用，material 含全部 5 节点、X 只出现一次（去重）。
    """
    g = InMemoryStore()
    g.add_node(Node(id="A", name="中心A", content="AAA", universe="__reality__"))
    g.add_node(Node(id="B", name="中心B", content="BBB", universe="__reality__"))
    g.add_node(Node(id="X", name="共享邻居", content="共享X的内容", universe="__reality__"))
    g.add_node(Node(id="Ao", name="A独有", content="A独有内容", universe="__reality__"))
    g.add_node(Node(id="Bo", name="B独有", content="B独有内容", universe="__reality__"))
    g.add_edge("A", "X")
    g.add_edge("A", "Ao")
    g.add_edge("B", "X")
    g.add_edge("B", "Bo")

    mock_llm.set_response("select_facts_write", _select([], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=8000)
    engine._traverse([g.get_node("A"), g.get_node("B")], "x", QueryContext())
    calls = [c for c in mock_llm.call_log if c["purpose"] == "select_facts_write"]
    assert len(calls) == 1
    material = calls[0]["free_args"]["material"]
    # 五个节点 name 都在合并 material 中
    for nm in ("中心A", "中心B", "共享邻居", "A独有", "B独有"):
        assert nm in material
    # X 作为**节点条目**只渲染一次（去重；关系边里被命名不计节点去重）。
    # 节点条目格式 "N. name (id=X)"；X 节点条目应只出现 1 次。
    x_node_entries = len(re.findall(r"\(id=X\)", material))
    assert x_node_entries == 1


def test_b2_shared_relation_edge_deduped(mock_llm):
    """共享关系边（同一条互斥边被两 fact-center 反查命中）仅计一次。

    一条互斥边 A —互斥— B：A、B 各自 get_relations 都返回它（双向索引）。
    合并视图 = A + B + 1 边；旧 bug 双计 = A + B + 2 边。T 卡中间 → 修复后合并。
    互斥边两端 MUST 为事实节点（in_memory 校验）。
    """
    from mcs.entities.graph import CLASS_FACT
    from mcs.core.token_budget import TokenBudget

    g = InMemoryStore()
    g.add_node(Node(id="A", name="事实A", content="命题A", node_class=CLASS_FACT, universe="__reality__"))
    g.add_node(Node(id="B", name="事实B", content="命题B", node_class=CLASS_FACT, universe="__reality__"))
    g.add_edge("A", "B", type="互斥")

    tb = TokenBudget(8000)
    node_map = {"A": g.get_node("A"), "B": g.get_node("B")}
    edge = _first_edge(g, "A", "B")
    edge_tok = tb.estimate_relation_edge(edge, node_map)
    single_count = tb.estimate_node(g.get_node("A")) + tb.estimate_node(g.get_node("B")) + edge_tok
    double_count = single_count + edge_tok
    budget = single_count + (double_count - single_count) // 2
    assert single_count <= budget < double_count

    mock_llm.set_response("select_facts_write", _select(["A", "B"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=budget)
    engine._traverse([g.get_node("A"), g.get_node("B")], "x", QueryContext())
    # 共享边仅计一次 → 合一批、一次调用
    assert _count_select_calls(mock_llm) == 1


# === B6：read-repair 合并补层级守门 + deferred（方案 A）===
# 修前 bug：_try_read_repair 合并后只查答案窗口预算（used_tokens+delta > T），
# 未查层级视图预算；超限时静默回滚 content 放弃合并。违反 spec unified-graph-schema
# 「合并产物 MUST 过守门、超 T MUST 挂起交写维护、MUST NOT 读路径同步 decide_hub」。
# 修后：补层级守门（中心 content + 下钻成员 > T）；超则不回滚 content、记 deferred
# 交 write_pipeline._run_compaction 异步消费。


def _hierarchy_graph(n_children=8, child_content="子节点内容xxx", dup_superset_extra=""):
    """构造中心 T（种子）+ n_children 个下钻成员 + 同名邻居 dup（合并入 T）。

    T 作 source、ci 作 target → get_out_hierarchy 返回 ci 们。dup 同名"同义"、与 T
    关联相邻；dup.content 为 T.content 的超集（``T.content + dup_superset_extra``），
    使 read-repair 合并时用更长的 incoming 替换 target content（content 增长）。
    """
    base_content = "目标中心内容"
    g = InMemoryStore()
    g.add_node(Node(id="T", name="同义", content=base_content, universe="__reality__"))
    for i in range(n_children):
        cid = f"c{i}"
        g.add_node(Node(id=cid, name=f"子{i}", content=child_content, universe="__reality__"))
        g.add_edge("T", cid)
    # 入口节点：同名"同义"、作 T 的邻居（T 反查 dup 时见到边）；content 为 T 的超集
    g.add_node(
        Node(id="dup", name="同义", content=base_content + dup_superset_extra, universe="__reality__")
    )
    g.add_edge("T", "dup")
    return g


def test_b6_hierarchy_over_t_defers_no_rollback(mock_llm):
    """同名超集 incoming⊇target 且 target 下钻成员已接近 T → 合并后层级超 T → 走 deferred。

    T 是种子（先入 accumulated、成 read-repair target），dup 同名超集 content → 合并
    替换为更长 content → target 层级（更长 content + 子节点）超 T → 走 deferred。
    断言：target_id 入 store.pending_compaction_nodes；content 未回滚（保留更长合并 content）；
    无同步 fanout（不调 decide_hub）。
    """
    # dup content = target + 长后缀（超集），合并后 target content 增长
    extra = " 扩展附加内容" + "z" * 60
    g = _hierarchy_graph(n_children=10, child_content="子节点内容abcdefghij", dup_superset_extra=extra)
    from mcs.core.token_budget import TokenBudget
    tb = TokenBudget(8000)
    target_node = g.get_node("T")
    children = g.get_out_hierarchy("T", universe="__reality__")
    target_only = tb.estimate_node(target_node)
    children_tok = sum(tb.estimate_node(c) for c in children)
    # T 卡在 target_only 与 target+children 之间（层级 = target+children；合并后 +delta 更超）
    budget = target_only + children_tok // 2
    hierarchy_before = target_only + children_tok
    assert target_only <= budget < hierarchy_before

    mock_llm.set_response("select_facts_write", _select(["T", "dup"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=budget)
    engine._traverse([g.get_node("T")], "x", QueryContext())

    # deferred：T 入 pending_compaction_nodes
    pending = getattr(g, "pending_compaction_nodes", None)
    assert pending is not None and "T" in pending
    # content 未回滚（合并保留：含超集后缀）
    assert extra in g.get_node("T").content
    # 无同步 fanout（read-repair 读路径不调 decide_hub）
    purposes = [c["purpose"] for c in mock_llm.call_log]
    assert "decide_hub" not in purposes


def test_b6_same_name_non_substring_no_gate_normal_merge(mock_llm):
    """同名非子串（content 不变）→ 守门不触发，正常合并（回归）。

    T 是种子（target），dup 同名但 content 与 T 非子串 → merge_content(无 LLM) 返回
    target 原 content（不碰）→ delta=0、层级无变化 → 不超 → 正常合并、不入 deferred。
    """
    # dup_superset_extra="" → dup.content == T.content（子串互含，merge 返回 target 不变）
    # 改用真正非子串：构造时 dup.content 恰为 base，再单独改成独立内容
    g = _hierarchy_graph(n_children=3, child_content="短", dup_superset_extra="")
    g.get_node("dup").content = "完全独立的不同内容xyz"  # 非子串
    budget = 8000  # 足够大，层级本就不超
    # 前置：dup.content 与 T.content 互不包含
    assert "完全独立的不同内容xyz" not in g.get_node("T").content
    assert "目标中心内容" not in g.get_node("dup").content
    mock_llm.set_response("select_facts_write", _select(["T", "dup"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=budget)
    engine._traverse([g.get_node("T")], "x", QueryContext())
    # 正常合并（dup 入别名）、不入 deferred；T content 未被改写（非子串不碰）
    assert g.get_node("T").content == "目标中心内容"
    pending = getattr(g, "pending_compaction_nodes", None)
    assert pending is None or "T" not in pending


def test_b6_same_name_superset_hierarchy_within_t_normal_merge(mock_llm):
    """同名超集但合并后层级仍 ≤ T → 正常合并落盘（回归）。

    dup.content ⊇ T.content（超集）→ merge 用更长 incoming 替换 target content；
    但层级（含子节点）仍 ≤ T → 不入 deferred、正常合并。
    """
    extra = " 扩展"
    g = _hierarchy_graph(n_children=2, child_content="短", dup_superset_extra=extra)
    from mcs.core.token_budget import TokenBudget
    tb = TokenBudget(8000)
    target_node = g.get_node("T")
    children = g.get_out_hierarchy("T", universe="__reality__")
    hierarchy = tb.estimate_node(target_node) + sum(tb.estimate_node(c) for c in children)
    # T 远大于层级 → 合并后层级仍 ≤ T
    budget = hierarchy + 5000
    assert budget >= hierarchy

    mock_llm.set_response("select_facts_write", _select(["T", "dup"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=budget)
    engine._traverse([g.get_node("T")], "x", QueryContext())
    # 合并保留：T content 含超集后缀；不入 deferred
    assert extra in g.get_node("T").content
    pending = getattr(g, "pending_compaction_nodes", None)
    assert pending is None or "T" not in pending


def test_b6_cross_universe_same_name_not_merged(mock_llm):
    """跨 universe 同名不进合并（回归 key 含 universe）。"""
    g = InMemoryStore()
    g.add_node(Node(id="T", name="曹操", content="正史曹操", universe="__reality__"))
    g.add_node(Node(id="dup", name="曹操", content="演义曹操", universe="sanguo_yanyi"))
    g.add_edge("dup", "T")  # 跨 universe 关联边（载重过滤会处理，但 _traverse 内仍可能见）
    mock_llm.set_response("select_facts_write", _select(["dup", "T"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=8000)
    accumulated, _ = engine._traverse([g.get_node("dup")], "x", QueryContext())
    # 跨 universe 同名不合并：T content 未被合并改写
    assert "演义曹操" not in g.get_node("T").content
    pending = getattr(g, "pending_compaction_nodes", None)
    assert pending is None or "T" not in pending


def test_b6_answer_window_still_guarded(mock_llm):
    """答案窗口仍由 used_tokens 守住（回归）：合并后 used_tokens+delta > T → 回滚 content。

    构造 target 单节点已接近 T、dup 合并后 delta 推其超 T（答案窗口超）→ 回滚、不合并。
    答案窗口守门在层级守门前（先查、超则回滚 return），故即便层级也会超、仍走回滚分支。
    """
    g = InMemoryStore()
    # target content 极长（接近 T）；dup 同名超集使 delta 把答案窗口推过 T
    big = "目标中心" + "x" * 2000
    g.add_node(Node(id="T", name="同义", content=big, universe="__reality__"))
    g.add_node(Node(id="dup", name="同义", content=big + "附加", universe="__reality__"))
    g.add_edge("dup", "T")
    from mcs.core.token_budget import TokenBudget
    tb = TokenBudget(8000)
    target_token = tb.estimate_node(g.get_node("T"))
    dup_token = tb.estimate_node(g.get_node("dup"))
    # T 卡在 target 与 dup 之间：dup 选中入 accumulated 后 used_tokens≈dup_token，
    # 再合并 T 的 delta（target→dup，更长）把 used_tokens 推过 T（答案窗口超）→ 回滚
    budget = target_token + (dup_token - target_token) // 2
    assert target_token <= budget

    mock_llm.set_response("select_facts_write", _select(["dup", "T"], []))
    engine = make_query_engine(g, mock_llm, max_rounds=1, token_budget=budget)
    engine._traverse([g.get_node("dup")], "x", QueryContext())
    # 答案窗口超 → 回滚 content（T 未被合并改写：仍是原 big）
    assert g.get_node("T").content == big


def test_b6_deferred_consumed_by_run_compaction(empty_graph, mock_llm):
    """端到端：deferred 在 write_pipeline._run_compaction 被消费 → 超限 target 经 fanout。

    流程：① query_engine read-repair 合并使 T 入 deferred；② 下次 ingest _run_compaction
    取出 deferred、喂 CompactionPlugin run()（forced，因层级超 T）。
    """
    from mcs.core.plugin_manager import PluginContext, PluginManager
    from mcs.core.query_engine import QueryEngine
    from mcs.core.token_budget import TokenBudget
    from mcs.core.write_pipeline import WritePipeline
    from mcs.entities.config import MCSConfig
    from mcs.entities.decisions import ConceptDraft, Decision
    from mcs.entities.graph import Node
    from mcs.interfaces.compaction_plugin import CompactionPluginInterface

    run_records: list[list] = []

    class _CapturingCompaction(CompactionPluginInterface):
        def get_name(self):
            return "capturing"

        def should_run(self, changed_nodes, store):
            return True

        def run(self, changed_nodes, store, llm_caller):
            run_records.append(list(changed_nodes))

    # 共享 store + 共享 pm（query_engine 与 write_pipeline 同 store）
    store = InMemoryStore()
    # 中心 T（种子，有子节点）+ 多子节点（层级将超 T）+ 同名超集邻居 dup
    base_content = "目标中心内容"
    store.add_node(Node(id="T", name="同义", content=base_content, universe="__reality__"))
    for i in range(12):
        store.add_node(Node(id=f"c{i}", name=f"子{i}", content="子节点内容abcdefgh", universe="__reality__"))
        store.add_edge("T", f"c{i}")
    # dup 同名、content 为 T 的超集（合并替换为更长 content）
    dup_extra = " 扩展附加" + "z" * 60
    store.add_node(Node(id="dup", name="同义", content=base_content + dup_extra, universe="__reality__"))
    store.add_edge("T", "dup")

    # 算 T 使层级超、答案窗口不超
    tb = TokenBudget(8000)
    target_node = store.get_node("T")
    children = store.get_out_hierarchy("T", universe="__reality__")
    target_only = tb.estimate_node(target_node)
    children_tok = sum(tb.estimate_node(c) for c in children)
    # T 卡在 target_only 与 target+children 之间
    budget = target_only + children_tok // 2
    assert target_only <= budget < target_only + children_tok

    pm = PluginManager()
    pm.register(mock_llm)
    cap = _CapturingCompaction()
    pm.register(cap)
    ctx = PluginContext(
        store=store, config=MCSConfig(), token_budget=TokenBudget(budget),
        context_renderer=None, plugin_manager=pm,  # type: ignore[arg-type]
    )
    pm.initialize_all(ctx)
    qe = QueryEngine(
        store=store, llm=mock_llm, plugin_manager=pm,
        token_budget=TokenBudget(budget), max_rounds=1, max_accumulated_nodes=20,
    )
    wp = WritePipeline(
        store=store, llm=mock_llm, query_engine=qe, plugin_manager=pm,
        token_budget=TokenBudget(budget), config=MCSConfig(),
    )

    # ① read-repair 触发 deferred（T 是种子、作 target；dup 超集 content 合并入 T）
    mock_llm.set_response("select_facts_write", _select(["T", "dup"], []))
    qe._traverse([store.get_node("T")], "x", QueryContext())
    pending = getattr(store, "pending_compaction_nodes", None)
    assert pending is not None and "T" in pending

    # ② 下次 ingest：_run_compaction 应消费 deferred
    # 必须有非空 concepts 才进 ⑥（空概念时 ingest 跳过压缩）——给一个 create 决策
    concept = ConceptDraft(name="新概念", content="")
    mock_llm.set_response("extract_concepts", [concept])
    mock_llm.set_response(
        "judge_relations",
        [Decision(action="create", concept=concept, edges_to=[])],
    )
    wp.ingest("anything")
    # deferred 队列被消费（清空）
    assert "T" not in getattr(store, "pending_compaction_nodes", set())
    # capturing compaction 的 run() 至少被调一次，且其输入含 T（deferred 节点）
    assert run_records, "CompactionPlugin.run() 未被调用"
    flat_ids = {n.id for batch in run_records for n in batch}
    assert "T" in flat_ids
