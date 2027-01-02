"""记忆 agent 的构造体系：``AgentConfig`` + ``AgentBuilder`` + ``create_agent`` 工厂。

编程式（kwargs）与 YAML（``AgentConfig.from_file``）双路径构造 ``MemoryAgent``（**不**
返回 FastAPI app；``create_app(agent)`` 仍是独立一层）。

**统一 LLM**（design D4/D6/D7）：单一 ``LLMConfig``（provider/model/api_key/base_url/
auth_token）同时驱动 agent 的 chat LLM（经 ``AGENT_LLM_REGISTRY`` 选 adapter）与 MCS 的
write/read LLM（经 ``PROVIDER_TO_MCS_LLM`` 映射插件，``plugin_configs`` key = 完整插件名
``f"{provider}_llm"``）。``mcs_config``（完整 MCSConfig）作逃逸口优先——想给 MCS 配不同
LLM 时用它（此时 agent chat LLM 仍取 ``llm``）。

详见 change ``memory-agent-builder`` 的 design.md（D6 resolve 顺序、P1–P6 厘清）。
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from mcs.core.graph import Graph
from mcs.core.index import Embedding
from mcs.core.llms import (
    AGENT_LLM_REGISTRY,
    AgentLLMInterface,
    build_llm,
)
from mcs.core.request_budget import RequestBudget
from mcs.entities.config import MCSConfig
from mcs.presets import Phase1Builder
from mcs.stores.graph_store import storage_layout
from mcs.utils.env_expand import expand_env
from mcs_agent.answerer import Answerer, PreferenceProvider
from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import ToolsetConfig
from mcs_agent.trace import ChatTrace

logger = logging.getLogger(__name__)

__all__ = [
    "LLMConfig",
    "AgentConfig",
    "AgentBuilder",
    "create_agent",
]

# Compatibility imports keep mcs_agent.llms working; the single source lives in mcs.core.llms.


@dataclass
class LLMConfig:
    """统一 LLM 配置（喂 agent adapter + MCS 插件）。

    Attributes:
        provider: ``"deepseek"`` | ``"ollama"`` | ``"claude"``（须在 ``AGENT_LLM_REGISTRY``；
            官方 openai 无 MCS 插件、不作统一 provider 键）。
        model: 模型名。
        api_key: API 密钥（openai-compat / claude x-api-key）。
        base_url: 端点；None → provider 默认（见 ``DEFAULT_BASE_URLS``）。
        auth_token: 仅 claude：Bearer 授权（claude_llm 优先于 api_key）；非 claude 忽略。
    """

    provider: str
    model: str
    api_key: str = ""
    base_url: str | None = None
    auth_token: str | None = None


@dataclass
class AgentConfig:
    """记忆 agent 的配置对象。

    Attributes:
        llm: 统一 LLM；缺则 ``build()`` 报错（agent chat 无后端，mcs_config 的 LLM 无
            tool-calling 救不了）。
        mcs_config: 完整 MCSConfig（逃逸口，优先；自带 MCS LLM）。与 db_path 同给则覆盖其
            sqlite path。
        db_path: 原生 Graph SQLite 路径；已有原生库直接打开，旧库须先一次性迁移。
        tools: 工具集配置（启用子集 / 覆盖参数）；默认启用全部内置工具。
        max_turns: 单次 chat 最大 LLM 轮次。
        summary_budget: 注入 system prompt 的图摘要字符预算。
        system_prompt: 系统提示词。
        on_trace: ``chat()`` 完成后的追踪回调（接收 ``ChatTrace``）。
    """

    llm: LLMConfig | None = None
    mcs_config: MCSConfig | None = None
    db_path: str | None = None
    tools: ToolsetConfig = field(default_factory=ToolsetConfig)
    max_turns: int = 8
    summary_budget: int = 1000
    system_prompt: str | None = None
    on_trace: Callable[[ChatTrace], None] | None = None
    answerer: Answerer | None = None
    preference_provider: PreferenceProvider | None = None
    request_budget: RequestBudget | None = None
    context_budget: int | None = None
    backend: AgentLLMInterface | None = None
    thinking: str | None = None
    embedding: Embedding | str | None = None
    view_bytes: int | None = None
    auto_split: bool = False
    auto_revise: bool = False
    trace_path: str | None = None
    allow_learn: bool = True
    storage: str | None = None
    evidence_guidance: bool = False
    citation_memory: bool = True
    checkpoint_mode: str = "final"
    wide_final_review: bool = False
    read_guidance: bool = False
    metacognition: bool = False
    metacognition_mode: str | None = None

    @classmethod
    def from_file(cls, path: str) -> AgentConfig:
        """从 YAML 加载 AgentConfig。

        YAML 承载：统一 ``llm``（含可选 ``auth_token``）+ 可选 ``mcs_config``（**指向独立
        mcs.yaml 的路径**，惰性调 ``MCSConfig.from_file`` 解析，复用其 preset/overlay/
        env_expand，不在 agent.yaml 重实现 MCSConfig 解析）+ db_path / tools / max_turns 等。
        ``on_trace`` 不从文件读（callable 不可序列化）。
        """
        try:
            import yaml  # 惰性 import（缺失报安装指引）
        except ImportError as exc:  # pragma: no cover - 环境依赖
            raise ImportError(
                "PyYAML 未安装；AgentConfig.from_file 需要 `pip install pyyaml`"
            ) from exc

        with open(path, encoding="utf-8") as f:
            raw_data = yaml.safe_load(f)
        if raw_data is None:
            raw_data = {}
        if not isinstance(raw_data, dict):
            raise ValueError(f"config root must be a mapping, got {type(raw_data).__name__}")
        data = expand_env(raw_data)
        known_keys = {
            "llm",
            "mcs_config",
            "db_path",
            "tools",
            "storage",
            "thinking",
            "view_bytes",
            "embedding",
            "auto_split",
            "auto_revise",
            "trace_path",
            "allow_learn",
            "evidence_guidance",
            "read_guidance",
            "metacognition",
            "metacognition_mode",
            "citation_memory",
            "request_budget",
            "context_budget",
            "max_turns",
            "checkpoint_mode",
            "wide_final_review",
            "summary_budget",
            "system_prompt",
        }
        unknown_keys = sorted(set(data) - known_keys)
        if unknown_keys:
            raise ValueError(f"Unknown AgentConfig key(s): {', '.join(unknown_keys)}")
        config_dir = Path(path).resolve().parent

        llm_data = data.get("llm")
        if llm_data is not None:
            if not isinstance(llm_data, dict):
                raise ValueError(f"agent.yaml llm section must be a mapping, got {type(llm_data).__name__}")
            # provider 为 LLMConfig 必填；缺则给清晰早失败（而非裸 TypeError: missing 'provider'）
            if not llm_data.get("provider"):
                raise ValueError(
                    "agent.yaml 的 llm 段缺 provider（须为 deepseek / ollama / claude）"
                )
            llm = LLMConfig(**llm_data)
        else:
            llm = None

        mcs_path = data.get("mcs_config")
        if mcs_path:
            resolved_mcs = Path(mcs_path)
            if not resolved_mcs.is_absolute():
                resolved_mcs = (config_dir / resolved_mcs).resolve()
            mcs_config = MCSConfig.from_file(str(resolved_mcs))
            sqlite_cfg = mcs_config.plugin_configs.get("sqlite_storage")
            if isinstance(sqlite_cfg, dict) and sqlite_cfg.get("path"):
                raw_db = str(sqlite_cfg["path"])
                if raw_db != ":memory:" and not Path(raw_db).is_absolute():
                    mcs_config = AgentBuilder._with_db_path(
                        mcs_config, str((resolved_mcs.parent / raw_db).resolve())
                    )
        else:
            mcs_config = None
        db_path = data.get("db_path")
        if db_path and str(db_path) != ":memory:" and not Path(str(db_path)).is_absolute():
            db_path = str((config_dir / str(db_path)).resolve())
        embedding = data.get("embedding")
        if isinstance(embedding, dict):
            embedding = Embedding(**embedding)
        elif isinstance(embedding, bool):
            embedding = Embedding() if embedding else None
        elif isinstance(embedding, str):
            if embedding.strip().lower() not in {"auto", "local", "http", "off"}:
                raise ValueError(
                    f"agent.yaml embedding mode must be auto/local/http/off, got {embedding!r}"
                )
        elif embedding is not None:
            raise ValueError(
                f"agent.yaml embedding must be a mapping, mode string, bool, or null, got {type(embedding).__name__}"
            )

        raw_tools = data.get("tools")
        if raw_tools is None:
            tools_data = {}
        elif isinstance(raw_tools, dict):
            tools_data = raw_tools
        else:
            raise ValueError(
                f"agent.yaml tools section must be a mapping, got {type(raw_tools).__name__}"
            )
        tools_params = tools_data.get("params")
        if tools_params is None:
            tools_params = {}
        elif not isinstance(tools_params, dict):
            raise ValueError(
                f"agent.yaml tools.params must be a mapping, got {type(tools_params).__name__}"
            )
        tools = ToolsetConfig(
            enabled=tools_data.get("enabled"),
            params=tools_params,
        )

        raw_budget = data.get("request_budget")
        if raw_budget is not None and not isinstance(raw_budget, dict):
            raise ValueError(
                f"agent.yaml request_budget section must be a mapping, got {type(raw_budget).__name__}"
            )

        return cls(
            llm=llm,
            mcs_config=mcs_config,
            db_path=db_path,
            tools=tools,
            storage=data.get("storage"),
            thinking=data.get("thinking"),
            view_bytes=data.get("view_bytes"),
            embedding=embedding,
            auto_split=data.get("auto_split", False),
            auto_revise=data.get("auto_revise", False),
            trace_path=data.get("trace_path"),
            allow_learn=data.get("allow_learn", True),
            evidence_guidance=data.get("evidence_guidance", False),
            read_guidance=data.get("read_guidance", False),
            metacognition=data.get("metacognition", False),
            metacognition_mode=data.get("metacognition_mode"),
            citation_memory=data.get("citation_memory", True),
            request_budget=(
                RequestBudget(**data["request_budget"])
                if data.get("request_budget") is not None
                else None
            ),
            context_budget=data.get("context_budget"),
            max_turns=data.get("max_turns", 8),
            checkpoint_mode=data.get("checkpoint_mode", "final"),
            wide_final_review=bool(data.get("wide_final_review", False)),
            summary_budget=data.get("summary_budget", 1000),
            system_prompt=data.get("system_prompt") or None,
        )


class AgentBuilder:
    """按 ``AgentConfig`` 构造 ``MemoryAgent``（见 design D6 resolve 顺序）。"""

    def __init__(self, config: AgentConfig) -> None:
        self.config = config

    def build(self) -> MemoryAgent:
        cfg = self.config
        if cfg.llm is None:
            raise ValueError("Missing LLM backend: AgentConfig.llm is required")
        if cfg.llm.provider not in AGENT_LLM_REGISTRY and cfg.llm.provider != "openai":
            raise ValueError(
                f"Unknown LLM provider: {cfg.llm.provider!r}; available: {sorted({*AGENT_LLM_REGISTRY, 'openai'})}"
            )
        if cfg.mcs_config is None and cfg.db_path is None:
            raise ValueError("Missing graph source: AgentConfig requires db_path or mcs_config")
        if cfg.storage not in (None, "graph"):
            raise ValueError("Plugin storage is migration-only; create_agent always uses Graph")

        path = cfg.db_path
        if path is None and cfg.mcs_config:
            path = cfg.mcs_config.plugin_configs.get("sqlite_storage", {}).get("path")
        if not path:
            raise ValueError("Graph storage requires a database path")
        if storage_layout(path) == "plugin":
            raise ValueError(
                "Legacy database detected; run `python -m mcs migrate --allow-estimate --source OLD --target NEW`"
            )

        llm = cfg.llm
        if cfg.thinking and (llm.provider == "claude" or cfg.backend is not None):
            raise ValueError("thinking requires a built-in OpenAI-compatible adapter")
        memory = None
        try:
            backend = cfg.backend or build_llm(
                llm.provider,
                llm.model,
                api_key=llm.api_key,
                base_url=llm.base_url,
                auth_token=llm.auth_token,
                thinking=cfg.thinking,
            )
            budget = cfg.request_budget or RequestBudget()
            if cfg.mcs_config is not None:
                native_config = self._with_db_path(cfg.mcs_config, path)
                memory = Phase1Builder(
                    native_config,
                    budget=budget,
                    embedding=cfg.embedding,
                    view_bytes=cfg.view_bytes,
                    auto_split=cfg.auto_split,
                    auto_revise=cfg.auto_revise,
                    trace_path=cfg.trace_path,
                ).build().graph
            else:
                memory = Graph(
                    path,
                    llm=backend,
                    embedding=cfg.embedding,
                    budget=budget,
                    view_bytes=12000 if cfg.view_bytes is None else cfg.view_bytes,
                    auto_split=cfg.auto_split,
                    trace_path=cfg.trace_path,
                    auto_revise=cfg.auto_revise,
                )
            memory.citation_memory = cfg.citation_memory
            enabled = [
                "search",
                "associate",
                "reason",
                "timeline",
                "recall",
                "read_source",
                "events_for",
            ]
            if cfg.auto_revise:
                enabled.append("revise")
            if cfg.allow_learn:
                enabled.append("learn")
            enabled = [
                name for name in enabled if cfg.tools.enabled is None or name in cfg.tools.enabled
            ]
            tools = ToolsetConfig(enabled=enabled, params=cfg.tools.params)
            agent = MemoryAgent(
                memory,
                backend,
                tools=tools,
                context_budget=cfg.context_budget,
                request_budget=budget,
                evidence_guidance=cfg.evidence_guidance,
                read_guidance=cfg.read_guidance,
                metacognition=cfg.metacognition,
                metacognition_mode=cfg.metacognition_mode,
                system_prompt=cfg.system_prompt,
                max_turns=cfg.max_turns,
                summary_budget=cfg.summary_budget,
                on_trace=cfg.on_trace,
                answerer=cfg.answerer,
                preference_provider=cfg.preference_provider,
                checkpoint_mode=cfg.checkpoint_mode,
                wide_final_review=cfg.wide_final_review,
            )
            return agent
        except Exception:
            try:
                if memory is not None:
                    memory.shutdown()
            except Exception:
                logger.warning("memory shutdown during failed build raised", exc_info=True)
            raise

    @staticmethod
    def _with_db_path(mcs_config: MCSConfig, db_path: str | None) -> MCSConfig:
        """返回 sqlite path 覆盖后的 mcs_config（**不污染原对象**）。

        用 ``dataclasses.replace`` 重建：浅拷贝 plugin_configs 顶层 + 新建 sqlite_storage
        内层 dict（setdefault 语义防空 key）。勿就地改 / 勿 deepcopy（mcs_config 含
        Callable parser 字段，deepcopy 会炸）。
        """
        if db_path is None:
            return mcs_config
        pc = dict(mcs_config.plugin_configs)
        pc["sqlite_storage"] = {**pc.get("sqlite_storage", {}), "path": db_path}
        return dataclasses.replace(mcs_config, plugin_configs=pc)

def create_agent(
    db_path: str | None = None,
    *,
    model: str | None = None,
    api_key: str = "",
    provider: str | None = None,
    base_url: str | None = None,
    llm: AgentLLMInterface | None = None,
    embedding: Embedding | str | None = None,
    thinking: str | None = None,
    auto_split: bool = False,
    auto_revise: bool = False,
    trace_path: str | None = None,
    view_bytes: int | None = None,
    allow_learn: bool | None = None,
    evidence_guidance: bool = False,
    read_guidance: bool = False,
    metacognition: bool = False,
    metacognition_mode: str | None = None,
    citation_memory: bool = True,
    budget: RequestBudget | None = None,
    storage: str | None = None,
    llm_provider: str | None = None,
    llm_api_key: str = "",
    llm_model: str | None = None,
    llm_base_url: str | None = None,
    llm_auth_token: str | None = None,
    mcs_config: MCSConfig | None = None,
    tools: ToolsetConfig | None = None,
    max_turns: int | None = None,
    summary_budget: int = 1000,
    system_prompt: str | None = None,
    request_budget: RequestBudget | None = None,
    context_budget: int | None = None,
    on_trace: Callable[[ChatTrace], None] | None = None,
    answerer: Answerer | None = None,
    preference_provider: PreferenceProvider | None = None,
    checkpoint_mode: str = "final",
    wide_final_review: bool = False,
) -> MemoryAgent:
    """Unified agent entry point. Existing files determine their storage layout."""
    if budget is not None and request_budget is not None and budget != request_budget:
        raise ValueError("Pass only one request budget")
    if provider and llm_provider and provider != llm_provider:
        raise ValueError("Conflicting providers")
    native_options = llm is not None or model is not None or provider is not None or storage == "graph"
    integrated = native_options or llm_provider is not None or llm_model is not None
    selected = provider or llm_provider or ("deepseek" if integrated else None)
    if selected is None:
        raise ValueError("provider or a directly injected llm is required")
    if llm is None and not (model or llm_model):
        raise ValueError("model is required")
    if storage not in (None, "graph"):
        raise ValueError("Only graph storage is supported. Migrate plugin databases first.")
    storage = "graph"
    writable = allow_learn if allow_learn is not None else not native_options
    cfg = AgentConfig(
        llm=LLMConfig(
            selected,
            model or llm_model or "",
            api_key or llm_api_key,
            base_url or llm_base_url,
            llm_auth_token,
        )
        if selected
        else None,
        backend=llm,
        storage=storage,
        embedding=embedding,
        thinking=thinking,
        auto_split=auto_split,
        auto_revise=auto_revise,
        trace_path=trace_path,
        allow_learn=writable,
        evidence_guidance=evidence_guidance,
        read_guidance=read_guidance,
        metacognition=metacognition,
        metacognition_mode=metacognition_mode,
        citation_memory=citation_memory,
        view_bytes=view_bytes,
        mcs_config=mcs_config,
        db_path=db_path,
        tools=tools or ToolsetConfig(),
        request_budget=budget or request_budget or RequestBudget(),
        context_budget=context_budget,
        max_turns=max_turns if max_turns is not None else (12 if integrated else 8),
        summary_budget=summary_budget,
        system_prompt=system_prompt,
        on_trace=on_trace,
        answerer=answerer,
        preference_provider=preference_provider,
        checkpoint_mode=checkpoint_mode,
        wide_final_review=wide_final_review,
    )
    return AgentBuilder(cfg).build()
