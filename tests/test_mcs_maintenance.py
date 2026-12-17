"""MCS.run_maintenance 错误隔离测试（Q1）。"""

from __future__ import annotations

import logging

from mcs.core.mcs import MCS
from mcs.core.plugin_manager import PluginManager
from mcs.entities.graph import CLASS_CONCEPT, Node
from mcs.interfaces.maintenance import MaintenanceInterface
from mcs.stores.in_memory import InMemoryStore


class _FailingPlugin(MaintenanceInterface):
    def get_name(self) -> str:
        return "failing"

    def should_run(self) -> bool:
        return True

    def run(self, store) -> None:  # type: ignore[override]
        raise RuntimeError("boom")


class _OkPlugin(MaintenanceInterface):
    def __init__(self) -> None:
        super().__init__()
        self.ran = False

    def get_name(self) -> str:
        return "ok"

    def should_run(self) -> bool:
        return True

    def run(self, store) -> None:  # type: ignore[override]
        self.ran = True


def test_run_maintenance_isolates_plugin_failure_and_continues(caplog):
    """Q1：单个维护插件抛异常时，run_maintenance 不崩溃、其余继续、失败者不入 ran。"""
    store = InMemoryStore()
    store.add_node(Node(id="n", name="n", content="", node_class=CLASS_CONCEPT))

    wm = PluginManager()
    ok = _OkPlugin()
    wm.register(_FailingPlugin())
    wm.register(ok)

    mcs = MCS(
        write_pipeline=None,  # type: ignore[arg-type]
        query_engine=None,  # type: ignore[arg-type]
        store=store,
        write_manager=wm,
        read_manager=PluginManager(),
    )

    with caplog.at_level(logging.ERROR):
        ran = mcs.run_maintenance(force=True)

    # 失败者不入 ran、成功者入 ran
    assert "ok" in ran
    assert "failing" not in ran
    # 后续插件仍继续执行（未被前一个异常打断）
    assert ok.ran is True
    # 失败以 ERROR 级别可见（不静默）
    assert any(
        r.levelno == logging.ERROR
        and "failing" in r.message
        and "维护插件" in r.message
        for r in caplog.records
    )


class _StubPipeline:
    """记录 run_compaction 调用的桩写入管线（用于 deferred 消费测试）。"""

    def __init__(self) -> None:
        self.calls: list[list] = []

    def run_compaction(self, changed_nodes: list) -> None:
        self.calls.append(list(changed_nodes))


def test_run_maintenance_consumes_read_repair_deferred():
    """concern 3：run_maintenance 先消费 read-repair deferred（pending_compaction_nodes）。

    纯查询不 ingest 场景下 read-repair 合并产物层级超 T 时挂入 pending；维护入口
    先调 write_pipeline.run_compaction([]) 走 fanout 收敛（与 ingest 阶段⑥同路径）。
    """
    store = InMemoryStore()
    store.pending_compaction_nodes = {"T"}  # 模拟 read-repair 挂起的待收敛节点
    stub = _StubPipeline()
    mcs = MCS(
        write_pipeline=stub,  # type: ignore[arg-type]
        query_engine=None,  # type: ignore[arg-type]
        store=store,
        write_manager=PluginManager(),
        read_manager=PluginManager(),
    )

    ran = mcs.run_maintenance(force=True)

    # pending 非空 → 调 run_compaction([]) 消费 deferred
    assert stub.calls == [[]]
    assert "read_repair_deferred" in ran
    # 实际清空由真实 _run_compaction 完成（test_traverse_primitives 端到端覆盖）


def test_run_maintenance_skips_compaction_when_no_deferred():
    """pending 为空（或无该属性）→ 不调 run_compaction（省 should_run 扫描）。"""
    store = InMemoryStore()  # 无 pending_compaction_nodes 属性
    stub = _StubPipeline()
    mcs = MCS(
        write_pipeline=stub,  # type: ignore[arg-type]
        query_engine=None,  # type: ignore[arg-type]
        store=store,
        write_manager=PluginManager(),
        read_manager=PluginManager(),
    )

    ran = mcs.run_maintenance(force=True)

    assert stub.calls == []  # 未调 run_compaction
    assert "read_repair_deferred" not in ran
