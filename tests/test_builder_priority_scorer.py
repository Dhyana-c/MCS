"""B4 回归测试——builder.build() 不再向 store 注入 priority_scorer。

历史问题：``mcs/core/builder.py`` 的 ``build()`` 曾运行时 import
``mcs.interfaces.priority_scorer.DefaultPriorityScorer`` 并显式注入
``SQLiteStore.initialize(priority_scorer=...)``，造成 core → interfaces 逆向依赖；
而 ``DefaultPriorityScorer`` 恒返回 0.0、``SQLiteStore.initialize`` 又对
``priority_scorer=None`` 自带兜底（``sqlite_store.py`` :120-121），故 builder 这行
注入功能冗余、只引入了反向依赖。

修复后：builder 不再传 ``priority_scorer``，由 store 兜底；等价性由下列用例保证。
"""

from __future__ import annotations

import os
import tempfile

from mcs.core.builder import MCSBuilder
from mcs.entities.config import MCSConfig
from mcs.interfaces.priority_scorer import DefaultPriorityScorer
from mcs.stores.in_memory import InMemoryStore
from mcs.stores.sqlite_store import SQLiteStore


class _TestBuilder(MCSBuilder):
    """测试用 Builder——只注册 deepseek_llm，其余插件名返回 None（跳过）。"""

    def get_plugin_class(self, name):
        from mcs.plugins.llm.deepseek_llm import DeepSeekLLMPlugin

        return DeepSeekLLMPlugin if name == "deepseek_llm" else None


class TestSQLiteStorePriorityScorerFallback:
    """SQLiteStore.initialize(priority_scorer=None) 自建 DefaultPriorityScorer。"""

    def test_initialize_none_falls_back_to_default(self, tmp_path):
        """传 priority_scorer=None 时 store 自建 DefaultPriorityScorer。"""
        store = SQLiteStore({"path": str(tmp_path / "t.db")})
        store.initialize(priority_scorer=None)
        try:
            assert store._priority_scorer is not None
            assert isinstance(store._priority_scorer, DefaultPriorityScorer)
        finally:
            store.shutdown()

    def test_initialize_default_argument_falls_back(self, tmp_path):
        """完全不传 priority_scorer（走默认值 None）同样自建兜底。"""
        store = SQLiteStore({"path": str(tmp_path / "t.db")})
        store.initialize()
        try:
            assert isinstance(store._priority_scorer, DefaultPriorityScorer)
        finally:
            store.shutdown()


class TestBuilderBuildPriorityScorerEquivalent:
    """builder.build() 走 SQLiteStore 分支后 _priority_scorer 仍为 DefaultPriorityScorer。"""

    @staticmethod
    def _build_sqlite(db_path: str):
        config = MCSConfig.knowledge_graph(write_llm="deepseek")
        config.plugin_configs["sqlite_storage"]["path"] = db_path
        return _TestBuilder(config).build()

    def test_build_sqlite_branch_uses_default_scorer(self, tmp_path):
        """build() SQLiteStore 分支：store._priority_scorer 是 DefaultPriorityScorer。"""
        db_path = str(tmp_path / "mcs.db")
        mcs = self._build_sqlite(db_path)
        try:
            store = mcs.store
            assert isinstance(store, SQLiteStore)
            assert isinstance(store._priority_scorer, DefaultPriorityScorer)
        finally:
            if hasattr(mcs, "store") and hasattr(mcs.store, "shutdown"):
                mcs.store.shutdown()

    def test_build_in_memory_branch_unaffected(self):
        """InMemoryStore 分支自带 DefaultPriorityScorer，不受 builder import 删除影响。"""
        config = MCSConfig.knowledge_graph(write_llm="deepseek")
        config.plugin_configs["sqlite_storage"]["path"] = ":memory:"
        mcs = _TestBuilder(config).build()
        # InMemoryStore 在构造时自建 DefaultPriorityScorer（与 builder 注入无关）
        assert isinstance(mcs.store, InMemoryStore)
        assert isinstance(mcs.store._priority_scorer, DefaultPriorityScorer)


class TestBuilderNoRuntimeInterfacesImport:
    """builder.py 运行时不再 import mcs.interfaces（消逆向依赖）。"""

    def test_builder_source_has_no_runtime_interfaces_import(self):
        """builder.py 源码中无运行时 ``from mcs.interfaces`` / ``import mcs.interfaces``。

        TYPE_CHECKING 块内的不算（不会在运行时执行）。
        """
        builder_path = os.path.join("mcs", "core", "builder.py")
        with open(builder_path, encoding="utf-8") as f:
            lines = f.readlines()

        in_type_checking = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("if TYPE_CHECKING"):
                in_type_checking = True
                continue
            if in_type_checking and stripped and not stripped.startswith("#"):
                # 离开 TYPE_CHECKING 块（出现非注释、非缩进的顶层语句即视为块结束）
                if not line.startswith(" ") and not line.startswith("\t"):
                    in_type_checking = False
            if in_type_checking:
                continue
            assert "from mcs.interfaces" not in line, (
                f"运行时不应 import mcs.interfaces，发现：{line!r}"
            )
            assert not (
                stripped.startswith("import mcs.interfaces")
                or "import mcs.interfaces" in stripped
            ), f"运行时不应 import mcs.interfaces，发现：{line!r}"

    def test_build_does_not_import_interfaces_at_runtime(self):
        """实际触发 build() 后，mcs.interfaces.priority_scorer 未必被 import

        （builder 不再触发；但 store 仍会 import——故这里只断言 builder 模块
        的 globals 不含该符号引用，作为辅助信号）。
        """
        import mcs.core.builder as builder_mod

        # builder 模块全局符号表不应有 DefaultPriorityScorer（删 import 后）
        assert "DefaultPriorityScorer" not in builder_mod.__dict__
