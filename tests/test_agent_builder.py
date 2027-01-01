"""构造体系测试：AgentBuilder / create_agent / AgentConfig（不连真实 LLM API）。

build() 只构造原生 Graph（建 SQLite）+ LLM backend 实例（不调 API），故无需真实 key。
"""

from __future__ import annotations

import os
import tempfile

import pytest
import yaml

from mcs import Graph
from mcs.entities.config import MCSConfig
from mcs_agent.builder import AgentBuilder, AgentConfig, LLMConfig, create_agent
from mcs_agent.graph_tools import PROMPT
from mcs_agent.llms import OpenAIAgentLLM
from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import ToolsetConfig


@pytest.fixture
def tmp_db():
    path = tempfile.mktemp(suffix=".db")
    yield path
    for p in (path, path + "-wal", path + "-shm"):
        if os.path.exists(p):
            try:
                os.remove(p)
            except PermissionError:
                pass  # sqlite 句柄偶尔延迟释放；临时文件，OS 自清


# === 步骤0 前置校验（两条独立判据） ===


def test_missing_llm_raises():
    with pytest.raises(ValueError, match="Missing LLM backend"):
        AgentBuilder(AgentConfig(llm=None, db_path="x.db")).build()


def test_missing_llm_with_mcs_config_also_raises():
    """只给 mcs_config 不给 llm 也报错（mcs_config 的 LLM 无 tool-calling，救不了 agent chat）。"""
    with pytest.raises(ValueError, match="Missing LLM backend"):
        AgentBuilder(AgentConfig(llm=None, mcs_config=MCSConfig.knowledge_graph())).build()


def test_missing_graph_source_raises():
    cfg = AgentConfig(llm=LLMConfig(provider="deepseek", model="m", api_key="k"))
    with pytest.raises(ValueError, match="Missing graph source"):
        AgentBuilder(cfg).build()


def test_unknown_provider_raises():
    cfg = AgentConfig(llm=LLMConfig(provider="unknown", model="m", api_key="k"), db_path="x.db")
    with pytest.raises(ValueError, match=r"Unknown LLM provider.*openai"):
        AgentBuilder(cfg).build()


def test_openai_provider_builds_native_graph(tmp_db):
    agent = create_agent(
        db_path=tmp_db, llm_provider="openai", llm_model="gpt-test", llm_api_key="k"
    )
    try:
        assert isinstance(agent.memory, Graph)
        assert isinstance(agent.memory.writer.llm, OpenAIAgentLLM)
        assert agent.memory.writer.llm.base_url == "https://api.openai.com/v1"
    finally:
        agent.memory.shutdown()


# === 统一 llm 喂 agent + Graph（后端配置的核心断言） ===


def test_direct_memory_agent_uses_native_tools_and_prompt():
    graph = Graph(":memory:")
    try:
        agent = MemoryAgent(graph, lambda *_: {})
        assert {"split", "merge", "get_cross_universe_edges", "link_cross_universe"}.isdisjoint(
            agent.dispatch
        )
        assert "events_for" in agent.dispatch
        assert PROMPT in agent.system_prompt
        search = next(s["function"] for s in agent.schemas if s["function"]["name"] == "search")
        assert search["parameters"]["properties"]["mode"]["enum"] == [
            "keyword",
            "vector",
            "hybrid",
        ]
    finally:
        graph.shutdown()


def test_factory_unified_llm_reaches_mcs_plugin(tmp_db):
    """统一 llm 的 api_key/model/base_url 必须实际到达 MCS 侧 deepseek_llm 插件
    （断言插件 config，而非仅 build 不报错——否则 plugin key 错配会静默漏过）。"""
    agent = create_agent(
        db_path=tmp_db, llm_provider="deepseek", llm_model="deepseek-chat", llm_api_key="sk-real"
    )
    try:
        plugin = agent.memory.writer.llm
        assert plugin.api_key == "sk-real"
        assert plugin.model == "deepseek-chat"
        assert plugin.base_url == "https://api.deepseek.com"  # provider 默认 base_url 填充
        expected = {"search", "associate", "reason", "timeline", "recall", "read_source", "learn", "events_for"}
        assert set(agent.dispatch) == expected
        assert len(agent.schemas) == len(expected)
        assert PROMPT in agent.system_prompt
    finally:
        agent.memory.shutdown()


def test_factory_filters_default_instructions(tmp_db):
    agent = create_agent(
        db_path=tmp_db, llm_provider="deepseek", llm_model="m", llm_api_key="k",
        tools=ToolsetConfig(enabled=["timeline", "arbitrate"]),
    )
    try:
        assert set(agent.dispatch) == {"timeline"}
        assert "- timeline:" not in agent.system_prompt
        assert "timeline" in agent.dispatch
        assert "recall" not in agent.system_prompt
        assert "learn" not in agent.system_prompt
    finally:
        agent.memory.shutdown()


def test_factory_custom_base_url(tmp_db):
    agent = create_agent(
        db_path=tmp_db, llm_provider="deepseek", llm_model="m", llm_api_key="k", llm_base_url="http://my:8080/v1"
    )
    try:
        plugin = agent.memory.writer.llm
        assert plugin.base_url == "http://my:8080/v1"  # 用户 base_url 覆盖默认
    finally:
        agent.memory.shutdown()


# === mcs_config 逃逸口 + 不污染 ===


def test_mcs_config_escape_no_mutation(tmp_db):
    mc = MCSConfig.knowledge_graph(write_llm="deepseek")
    before = mc.plugin_configs["sqlite_storage"]["path"]
    agent = create_agent(mcs_config=mc, db_path=tmp_db, llm_provider="deepseek", llm_model="x", llm_api_key="k")
    try:
        assert mc.plugin_configs["sqlite_storage"]["path"] == before  # 原 MCSConfig 未被污染
    finally:
        agent.memory.shutdown()


# === claude auth_token 同源种入 agent + MCS ===


def test_claude_auth_token_sown_into_mcs(tmp_db):
    agent = create_agent(
        db_path=tmp_db, llm_provider="claude", llm_model="claude-3-5-sonnet-latest",
        llm_api_key="sk", llm_auth_token="bt",
    )
    try:
        cl = agent.memory.writer.llm
        assert cl.auth_token == "bt"  # auth_token 同源种入 MCS（claude_llm auth_token 优先）
    finally:
        agent.memory.shutdown()


def test_claude_agent_backend_uses_auth_token(tmp_db):
    """agent 侧 AnthropicAgentLLM 也接 auth_token（Bearer）。"""
    from mcs_agent.llms import AnthropicAgentLLM

    agent = create_agent(
        db_path=tmp_db, llm_provider="claude", llm_model="m", llm_api_key="sk", llm_auth_token="bt"
    )
    try:
        assert isinstance(agent.llm, AnthropicAgentLLM)
        assert agent.llm.auth_token == "bt"
    finally:
        agent.memory.shutdown()


# === db_path 指向已有图谱（加载流程不崩） ===


def test_db_path_rebuild_existing(tmp_db):
    """同 db_path 二次 build 直接重开同一个原生 Graph。"""
    a1 = create_agent(db_path=tmp_db, llm_provider="deepseek", llm_model="m", llm_api_key="k")
    a1.memory.shutdown()
    a2 = create_agent(db_path=tmp_db, llm_provider="deepseek", llm_model="m", llm_api_key="k")
    try:
        assert isinstance(a2.memory, Graph)
        assert a2.memory.store is not None
    finally:
        a2.memory.shutdown()


# === AgentConfig.from_file（YAML 路径） ===


def _write_yaml(tmp_path, name: str, data: dict) -> str:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return str(path)


def test_from_file_unified_llm_reaches_mcs(tmp_path, tmp_db):
    """YAML 承载统一 llm：from_file → build 后 api_key/model 到达 MCS deepseek_llm 插件。"""
    agent_yaml = _write_yaml(
        tmp_path,
        "agent.yaml",
        {
            "llm": {"provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-yaml"},
            "db_path": tmp_db,
        },
    )
    agent = AgentBuilder(AgentConfig.from_file(agent_yaml)).build()
    try:
        plugin = agent.memory.writer.llm
        assert plugin.api_key == "sk-yaml"
        assert plugin.model == "deepseek-chat"
        expected = {"search", "associate", "reason", "timeline", "recall", "read_source", "learn", "events_for"}
        assert set(agent.dispatch) == expected
        assert len(agent.schemas) == len(expected)
    finally:
        agent.memory.shutdown()


def test_from_file_missing_llm_provider_raises(tmp_path):
    """llm 段缺 provider → 清晰 ValueError（非裸 TypeError: missing 'provider'）。"""
    agent_yaml = _write_yaml(tmp_path, "agent.yaml", {"llm": {"model": "x"}, "db_path": "x.db"})
    with pytest.raises(ValueError, match="缺 provider"):
        AgentConfig.from_file(agent_yaml)


def test_from_file_no_llm_section(tmp_path):
    """无 llm 段 → from_file 产出 llm=None（build 时再由步骤0 报缺 LLM），相对 db_path 按 yaml 目录解析。"""
    agent_yaml = _write_yaml(tmp_path, "agent.yaml", {"db_path": "x.db"})
    cfg = AgentConfig.from_file(agent_yaml)
    assert cfg.llm is None
    assert cfg.db_path == str((tmp_path / "x.db").resolve())


def test_from_file_mcs_config_path(tmp_path):
    """mcs_config 段指向独立 mcs.yaml 路径 → 惰性调 MCSConfig.from_file 解析。"""
    mcs_yaml = _write_yaml(
        tmp_path, "mcs.yaml", {"preset": "knowledge_graph", "write_llm": "deepseek"}
    )
    agent_yaml = _write_yaml(
        tmp_path,
        "agent.yaml",
        {
            "llm": {"provider": "deepseek", "model": "m", "api_key": "k"},
            "mcs_config": mcs_yaml,
        },
    )
    cfg = AgentConfig.from_file(agent_yaml)
    assert cfg.mcs_config is not None
    assert cfg.mcs_config.write_llm == "deepseek_llm"  # preset 工厂消费 write_llm


# === mcs_config 逃逸口：分源（agent 取 llm、MCS 取 mcs_config） ===


def test_mcs_config_escape_split_source(tmp_db):
    """同时给 llm(deepseek) + mcs_config(claude)：agent chat 取 llm、MCS 取 mcs_config。"""
    mc = MCSConfig.knowledge_graph(write_llm="claude")
    agent = create_agent(
        mcs_config=mc,
        db_path=tmp_db,
        llm_provider="deepseek",
        llm_model="m",
        llm_api_key="k",
    )
    try:
        # agent chat 后端取自统一 llm（deepseek → OpenAIAgentLLM）
        assert isinstance(agent.llm, OpenAIAgentLLM)
        # Graph 写入后端取自 mcs_config，agent chat 后端保持 deepseek。
        from mcs_agent.llms import AnthropicAgentLLM

        assert isinstance(agent.memory.writer.llm, AnthropicAgentLLM)
        assert agent.memory.writer.llm is not agent.llm
    finally:
        agent.memory.shutdown()


def test_mcs_config_token_budget_preserved_and_overridable(tmp_path, tmp_db):
    mc = MCSConfig.knowledge_graph(write_llm="deepseek")
    mc.token_budget = 4096
    agent = create_agent(
        mcs_config=mc, db_path=tmp_db, llm_provider="deepseek", llm_model="m", llm_api_key="k"
    )
    try:
        assert agent.memory.view_bytes == 4096
    finally:
        agent.memory.shutdown()

    agent_override = create_agent(
        mcs_config=mc,
        db_path=tmp_db,
        llm_provider="deepseek",
        llm_model="m",
        llm_api_key="k",
        view_bytes=2048,
    )
    try:
        assert agent_override.memory.view_bytes == 2048
    finally:
        agent_override.memory.shutdown()

    yaml_path = _write_yaml(
        tmp_path,
        "agent_view.yaml",
        {
            "llm": {"provider": "deepseek", "model": "m", "api_key": "k"},
            "db_path": tmp_db,
            "view_bytes": 3072,
        },
    )
    cfg = AgentConfig.from_file(yaml_path)
    assert cfg.view_bytes == 3072


def test_agent_config_from_file_expands_env_and_resolves_relative_paths(tmp_path, monkeypatch):
    from pathlib import Path

    from mcs.utils.env_expand import EnvExpansionError

    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    mcs_yaml = cfg_dir / "nested_mcs.yaml"
    mcs_yaml.write_text(
        "write_llm: deepseek_llm\n"
        "plugin_configs:\n"
        "  deepseek_llm:\n"
        "    api_key: ${TEST_MCS_KEY}\n"
        "    model: deepseek-chat\n",
        encoding="utf-8",
    )
    agent_yaml = cfg_dir / "agent.yaml"
    agent_yaml.write_text(
        "llm:\n"
        "  provider: deepseek\n"
        "  model: deepseek-chat\n"
        "  api_key: ${TEST_MCS_KEY}\n"
        "mcs_config: nested_mcs.yaml\n"
        "db_path: data/mem.db\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("TEST_MCS_KEY", raising=False)
    with pytest.raises(EnvExpansionError, match="TEST_MCS_KEY"):
        AgentConfig.from_file(str(agent_yaml))

    monkeypatch.setenv("TEST_MCS_KEY", "sk-env-ok")
    cfg = AgentConfig.from_file(str(agent_yaml))
    assert cfg.llm is not None and cfg.llm.api_key == "sk-env-ok"
    assert cfg.mcs_config is not None
    assert cfg.mcs_config.plugin_configs["deepseek_llm"]["api_key"] == "sk-env-ok"
    assert cfg.db_path == str((cfg_dir / "data" / "mem.db").resolve())

    bad_yaml = cfg_dir / "bad.yaml"
    bad_yaml.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        AgentConfig.from_file(str(bad_yaml))
    assert Path(str(agent_yaml)).is_file()
