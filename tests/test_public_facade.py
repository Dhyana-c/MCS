"""Public contracts for the single-core native graph and legacy facade."""

import json

import pytest

from mcs import Graph, create_mcs
from mcs.core.errors import MemoryShuttingDown
from mcs.core.graph import Graph as NativeGraph
from mcs.core.mcs import MCS
from mcs.core.request_budget import RequestBudget
from mcs.entities.config import MCSConfig
from mcs.entities.decisions import IngestInput, SourceData
from mcs.presets import Phase1Builder
from mcs.stores.graph_store import storage_layout
from mcs_agent import create_agent
from tests.graph_helpers import counter, provider


def test_create_mcs_builds_only_graph(tmp_path):
    path = tmp_path / "facade.db"
    mcs = create_mcs(db_path=str(path))
    try:
        assert isinstance(mcs.graph, NativeGraph)
        assert mcs.graph.budget.strict is True
        assert storage_layout(path) == "graph"
        with pytest.raises(NotImplementedError, match="Legacy runtime plugins"):
            _ = mcs.write_manager
        with pytest.raises(NotImplementedError, match="Legacy runtime plugins"):
            mcs.get_plugin("deepseek_llm")
    finally:
        mcs.shutdown()


def test_unmappable_legacy_config_fails_before_creating_database(tmp_path):
    path = tmp_path / "unsupported.db"
    config = MCSConfig.knowledge_graph(write_llm="deepseek", read_llm="claude")
    config.plugin_configs["sqlite_storage"]["path"] = str(path)
    with pytest.raises(NotImplementedError, match="distinct read/write"):
        Phase1Builder(config).build()
    assert not path.exists()

    config = MCSConfig.knowledge_graph()
    config.prompt_overrides = {"extract_concepts": {"system": "custom"}}
    config.plugin_configs["sqlite_storage"]["path"] = str(path)
    with pytest.raises(NotImplementedError, match="prompt_overrides"):
        Phase1Builder(config).build()
    assert not path.exists()


def test_legacy_ingest_exposes_native_commit_and_replays_event(tmp_path):
    empty = {"entities": [], "facts": [], "events": []}
    graph = Graph(
        tmp_path / "write.db",
        llm=provider(lambda _: {"content": json.dumps(empty)}),
        budget=RequestBudget(counter=counter),
    )
    mcs = MCS(graph)
    try:
        data = IngestInput(content="一次结构化写入", timestamp="2026-01-02T03:04:05+08:00")
        first = mcs.ingest(data)
        second = mcs.ingest(data)
        assert first.persisted and first.changed == [] and first.event_node is None
        assert first.native_result.structured_event_id == second.native_result.structured_event_id
        event = graph.store.rows(
            "SELECT raw,start,end,content FROM events WHERE id=?",
            first.native_result.structured_event_id,
        )[0]
        assert event["raw"] == data.timestamp and event["content"] == data.content
        assert event["start"].endswith("+00:00")
        assert graph.evidence(first.native_result.structured_event_id)[0]["quote"] == data.content
        assert len(graph.store.rows("SELECT id FROM events")) == 1
    finally:
        mcs.shutdown()


def test_legacy_source_endorses_entities_and_facts():
    graph = Graph(":memory:")
    graph.writer.ask = lambda *args: {
        "entities": [
            {"id": "a", "name": "张三", "quote": "张三"},
            {"id": "b", "name": "甲", "quote": "甲"},
        ],
        "facts": [{"text": "张三在甲工作", "refs": ["a", "b"], "quote": "张三在甲工作"}],
        "events": [],
    }
    try:
        ctx = MCS(graph).ingest(
            IngestInput(
                content="张三在甲工作。",
                source=SourceData(
                    name="原始档案", chunks=[{"content": "档案第一段", "chunk_id": "c1"}]
                ),
            )
        )
        source_ids = ctx.metadata["source_ids"]
        assert len(source_ids) == 1
        for key in [*ctx.native_result.entity_ids.values(), *ctx.native_result.fact_ids]:
            evidence = graph.evidence(key)
            assert any(
                item["source"] == source_ids[0] and item["evidence_kind"] == "endorsement"
                for item in evidence
            )
            assert any(item["evidence_kind"] == "quote" for item in evidence)
            assert "档案第一段" in graph.read_source(key, scope="chunk")
    finally:
        graph.shutdown()


def test_legacy_source_and_content_roll_back_together():
    graph = Graph(":memory:")

    def fail(*args):
        raise RuntimeError("mock extraction failure")

    graph.writer.ask = fail
    try:
        with pytest.raises(RuntimeError, match="mock extraction failure"):
            MCS(graph).ingest(
                IngestInput(
                    content="主文抽取将失败",
                    source=SourceData(name="原始档案", chunks=[{"content": "资料块"}]),
                )
            )
        assert graph.store.rows("SELECT id FROM documents") == []
        assert graph.store.rows("SELECT obj FROM endorsements") == []
    finally:
        graph.shutdown()


def test_generalize_is_read_only_and_summary_is_deterministic(tmp_path):
    graph = Graph(
        tmp_path / "read.db",
        llm=provider(lambda _: {"content": "共同主题"}),
        budget=RequestBudget(counter=counter),
    )
    try:
        assert graph.graph_summary() == ""
        result = graph.ingest(
            "甲是组织",
            data={
                "entities": [{"id": "a", "name": "甲", "quote": "甲"}],
                "facts": [],
                "events": [],
            },
        )
        before = graph.store.db.total_changes
        assert graph.generalize([result["entities"]["a"], "missing"], "组织") == "共同主题"
        assert graph.store.db.total_changes == before
        assert "Entities 1" in graph.graph_summary()
    finally:
        graph.shutdown()
    with pytest.raises(MemoryShuttingDown):
        graph.search("甲")
    graph.shutdown()  # Idempotent lifecycle for concurrent facade cleanup.


def test_legacy_agent_parameters_still_build_native_graph(tmp_path):
    agent = create_agent(
        db_path=str(tmp_path / "legacy-agent.db"),
        llm_provider="deepseek",
        llm_model="deepseek-chat",
        llm_api_key="test",
    )
    try:
        assert isinstance(agent.memory, NativeGraph)
        assert agent.memory.writer.llm is agent.llm
        assert agent.request_budget.strict is True
        assert agent.memory.budget is agent.request_budget
        assert "learn" in agent.dispatch
    finally:
        agent.memory.shutdown()


def test_package_dependency_boundaries_are_clean():
    """``mcs`` must not import upper layers, and ``mcs_agent`` must not import ``mcs`` privates."""
    import ast
    from pathlib import Path

    import mcs

    assert not hasattr(mcs, "create_agent")
    mcs_root = Path(mcs.__file__).resolve().parent
    forbidden = {"mcs_agent", "mcs_mcp", "bench"}
    violations = []
    for py in sorted(mcs_root.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in forbidden:
                    violations.append(f"{py}:{node.lineno} from {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in forbidden:
                        violations.append(f"{py}:{node.lineno} import {alias.name}")
    assert violations == [], f"Reverse imports in mcs/: {violations}"

    agent_root = mcs_root.parent / "mcs_agent"
    private_imports = []
    for py in sorted(agent_root.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.split(".")[0] == "mcs"
            ):
                for alias in node.names:
                    if alias.name.startswith("_"):
                        private_imports.append(
                            f"{py}:{node.lineno} from {node.module} import {alias.name}"
                        )
    assert private_imports == [], f"Private mcs imports in mcs_agent/: {private_imports}"


def test_product_tests_do_not_depend_on_bench():
    """``tests/`` covers the product; dataset-specific helpers live under ``bench/tests/``."""
    import ast
    from pathlib import Path

    violations = []
    for py in sorted(Path(__file__).resolve().parent.glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
            elif isinstance(node, ast.Import):
                names.extend(alias.name for alias in node.names)
            violations += [
                f"{py.name}:{node.lineno} {name}" for name in names if name.split(".")[0] == "bench"
            ]
    assert violations == [], f"Product tests import bench: {violations}"


def test_lazy_imports_are_limited_to_optional_dependencies():
    """Imports live at module top; lazy imports are only for optional extras (CLAUDE.md)."""
    import ast
    from pathlib import Path

    import mcs

    optional_roots = {
        "numpy",
        "anthropic",
        "openai",
        "onnxruntime",
        "tokenizers",
        "filelock",
        "yaml",
        "uvicorn",
        "mcp",
    }
    # Project modules that only load once their extra is installed.
    optional_project = {
        "mcs_agent.app",  # [agent] extra
        "mcs_mcp.server",  # [mcp] extra
        (1, "local_embedding"),  # mcs.core.local_embedding needs the [local] extra
    }
    root = Path(mcs.__file__).resolve().parent.parent
    violations = []
    for base in (root / "mcs", root / "mcs_agent", root / "mcs_mcp", root / "mcs_cli.py"):
        for py in sorted(base.rglob("*.py") if base.is_dir() else [base]):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for sub in ast.walk(node):
                    if isinstance(sub, ast.ImportFrom):
                        allowed = (
                            sub.module in optional_project
                            or (sub.level, sub.module) in optional_project
                            or (sub.module or "").split(".")[0] in optional_roots
                        )
                    elif isinstance(sub, ast.Import):
                        allowed = sub.names[0].name.split(".")[0] in optional_roots
                    else:
                        continue
                    if not allowed:
                        violations.append(f"{py.relative_to(root).as_posix()}:{sub.lineno}")
    assert violations == [], f"Lazy imports outside optional dependencies: {violations}"


def test_mcs_builder_accepts_graph_overrides_without_mutation(tmp_path):
    from mcs.core.builder import MCSBuilder

    path = tmp_path / "override.db"
    cfg = MCSConfig.knowledge_graph(write_llm="deepseek")
    cfg.token_budget = 8000
    cfg.plugin_configs["sqlite_storage"]["path"] = str(path)
    mcs_obj = MCSBuilder(
        cfg,
        budget=RequestBudget(strict=False),
        view_bytes=3072,
        auto_split=True,
        auto_revise=True,
    ).build()
    try:
        assert mcs_obj.graph.view_bytes == 3072
        assert mcs_obj.graph.index.hop_bytes == 3072
        assert mcs_obj.graph.auto_split is True
        assert mcs_obj.graph.auto_revise is True
        assert mcs_obj.graph.budget.strict is False
        assert mcs_obj.graph.writer.budget is mcs_obj.graph.budget
    finally:
        mcs_obj.shutdown()


def test_native_agent_budget_and_storage(tmp_path):
    from mcs_agent.loop import MemoryAgent

    llm = provider(lambda _: pytest.fail("sent"))
    graph = Graph(tmp_path / "test.db", llm=llm)
    try:
        agent = MemoryAgent(graph, llm)
        assert agent.request_budget is graph.budget
        assert "Budget guard" in agent.chat("query")
        wrapped = MemoryAgent(MCS(graph), llm)
        assert wrapped.memory is graph and wrapped.request_budget is graph.budget
        with pytest.raises(ValueError, match="storage"):
            create_agent(":memory:", llm=llm, storage="plugin")
    finally:
        graph.shutdown()


def test_endorsement_promotion(tmp_path):
    calls = []
    llm = provider(
        lambda _: calls.append(1) or {"content": '{"entities":[],"facts":[],"events":[]}'}
    )
    graph = Graph(tmp_path / "test.db", llm=llm, budget=RequestBudget(strict=False))
    try:
        first = graph.ingest("summary", endorsements=[dict(doc="d", content="raw")])
        calls.clear()
        result = graph.ingest("raw", doc="d")
        assert calls == [1]
        assert result["source"] == first["endorsement_sources"][0]
        assert graph.ingest("raw", doc="d")["duplicate"]
        assert calls == [1]
    finally:
        graph.shutdown()


def test_atomic_manifest(tmp_path):
    graph = Graph(tmp_path / "test.db")
    graph.writer.ask = lambda *_: {"entities": [], "facts": [], "events": []}
    try:
        facade = MCS(graph)
        with pytest.raises(ValueError):
            facade.ingest(IngestInput(content="bad", timestamp="invalid"), doc="v", version="1")
        assert not graph.store.rows("SELECT id FROM originals")
        assert facade.ingest("fixed", doc="v", version="1").persisted
    finally:
        graph.shutdown()


def test_old_endorsement_upgrade_and_failed_promotion(tmp_path):
    path = tmp_path / "old.db"
    graph = Graph(path)
    try:
        result = graph.ingest(
            "Alice",
            data={
                "entities": [{"id": "a", "name": "Alice", "quote": "Alice"}],
                "facts": [],
                "events": [],
            },
            endorsements=[dict(doc="d", content="raw")],
        )
        source = result["endorsement_sources"][0]
        with graph.store.write() as db:
            db.execute("DROP TABLE unextracted")
    finally:
        graph.shutdown()
    empty = {"entities": [], "facts": [], "events": []}
    graph = Graph(path)
    try:
        with pytest.raises(ValueError):
            graph.ingest("raw", doc="d", data=empty, structured_timestamp="invalid")
        assert graph.store.rows("SELECT source FROM unextracted WHERE source=?", source)
        assert graph.ingest("raw", doc="d", data=empty)["source"] == source
    finally:
        graph.shutdown()
    graph = Graph(path)
    try:
        assert graph.ingest("raw", doc="d")["duplicate"]
    finally:
        graph.shutdown()
