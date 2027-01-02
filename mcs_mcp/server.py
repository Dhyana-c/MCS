"""MCS MCP（stdio）server —— 把 query / ingest 包成 MCP 工具（后端走 mcs_agent）。

设计要点（见 openspec/changes/mcp-via-agent/design.md）：

- **后端走 mcs_agent**：``MCPServer`` 持有 ``MemoryAgent``（经 ``create_agent`` 构造）而非
  ``MCS`` 实例。``query`` → ``agent.chat``（ReAct 多步探索、返自然语言答复文本），
  ``ingest`` → ``agent.memory.learn``（原生 ``Graph`` 写图原语，不经 agent ReAct loop）。
  ``mcs_mcp`` 不直接 import ``mcs.query`` / ``mcs.ingest`` / ``mcs.presets`` / ``mcs.rendering``。
- **LLM 复用 MCS yaml**：从 ``MCSConfig.plugin_configs`` 反推 ``LLMConfig``（识别
  ``{deepseek,ollama,claude}_llm`` 键），不新增配置文件、不要求 ``AGENT_LLM_*`` env。
- **线程模型**：原生 Graph 用锁串行化写入并维护 Store 关闭状态；``mcs_mcp`` 外层仅
  ``asyncio.to_thread`` 桥（不阻塞 stdio 事件循环），不自建 executor。
- **shutdown**：进程退出调 ``agent.memory.shutdown()``，幂等关闭原生 Store。
- **mcp 惰性 import**：``mcp`` 包仅在 ``build_fastmcp`` / ``main`` 内按需 import，缺失时报
  ``pip install mcs-core[mcp]``。``import mcs_mcp.server`` 在 mcp 未装时仍可导入（核心库不受影响）。
- **宿主工具分档**：``--tools core``（默认）只暴露 ``search`` / ``read_source`` / ``restore``——冻结评测
  里九成以上调用和几乎全部被采用的证据都来自前两者，``restore`` 是超限分组后的续读伴生；
  ``--tools full`` 暴露全部原生只读工具。``learn`` / ``revise`` 不受档位影响，仍由各自 flag 决定。

工具处理函数（``MCPServer.run_query`` / ``run_ingest``）不依赖 mcp SDK，可独立单测
（注入脚本化 agent）；结果来自 ``agent.chat`` / ``agent.memory.learn``。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Any

from mcs.core.graph import Graph
from mcs.core.index import configured_embedding
from mcs.core.request_budget import RequestBudget
from mcs.core.step_ingest import IngestSessionManager
from mcs.entities.config import MCSConfig
from mcs_agent.builder import create_agent
from mcs_agent.host_session import DEFAULT_MAX_OUTPUT_BYTES, HostSessionManager
from mcs_agent.llms import AGENT_LLM_REGISTRY
from mcs_agent.loop import MemoryAgent
from mcs_agent.tools import ToolsetConfig

logger = logging.getLogger(__name__)

__all__ = ["HOST_TOOL_TIERS", "MCPServer", "HostNativeMCPServer", "main"]

# Host-native tool tiers: names to expose, or ``None`` for every native tool.
# ``learn`` / ``revise`` are appended by their flags and are not listed here.
HOST_TOOL_TIERS: dict[str, tuple[str, ...] | None] = {
    "core": ("search", "read_source", "restore"),
    "full": None,
}
DEFAULT_HOST_TOOLS = "core"


class _McpConfigError(Exception):
    """mcs_mcp 配置反推失败（无 agent 可用 LLM 插件 / 多 LLM 歧义 / provider 不支持 / 缺字段）。

    ``main`` 捕获 → stderr + ``return 1``，不让 ``AgentBuilder`` 抛裸 ``ValueError``、
    也不静默取错 LLM（防 silent pick wrong LLM）。
    """


def _parse_cli_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mcs-mcp",
        description=(
            "MCS MCP server (stdio). Supports legacy YAML mode (query/ingest) and "
            "keyless --host-native mode (shared native Graph tools)."
        ),
    )
    parser.add_argument(
        "--config",
        "-c",
        help="path to MCS YAML config (overrides the MCS_CONFIG env var)",
    )
    parser.add_argument(
        "--allow-estimate",
        action="store_true",
        help="allow local UTF-8 byte estimation instead of a verified provider counter",
    )
    parser.add_argument(
        "--host-native",
        action="store_true",
        help="serve shared native Graph tools directly without an MCS API key",
    )
    parser.add_argument(
        "--db",
        help="path to native SQLite graph database (required with --host-native)",
    )
    parser.add_argument(
        "--allow-learn",
        action="store_true",
        help="enable host-driven incremental learn tool (host-native mode only)",
    )
    parser.add_argument(
        "--allow-revise",
        action="store_true",
        help="enable pending revise proposal tool (host-native mode only; no self-approval)",
    )
    parser.add_argument(
        "--tools",
        choices=tuple(HOST_TOOL_TIERS),
        default=DEFAULT_HOST_TOOLS,
        help=(
            "host-native tool tier: 'core' exposes search/read_source/restore (default), "
            "'full' exposes every native read tool (host-native mode only)"
        ),
    )
    parser.add_argument(
        "--no-learn",
        action="store_true",
        help="disable write/ingest tools in legacy --config mode",
    )
    parser.add_argument(
        "--max-output-bytes",
        type=int,
        default=None,
        help=f"maximum serialized UTF-8 bytes per host-native tool response (default {DEFAULT_MAX_OUTPUT_BYTES})",
    )
    parser.add_argument(
        "--max-tasks",
        type=int,
        default=None,
        help="maximum concurrent task handles retained in memory (default 64)",
    )
    parser.add_argument(
        "--task-ttl",
        type=int,
        default=None,
        help="idle task handle TTL in seconds (default 1800)",
    )
    args = parser.parse_args(argv)
    args.allow_estimate = args.allow_estimate or os.environ.get(
        "MCS_ALLOW_ESTIMATE", ""
    ).strip().lower() in {"1", "true", "yes", "on"}
    if not args.host_native:
        args.config = args.config or os.environ.get("MCS_CONFIG")
    return args


def _resolve_cli_args(argv: list[str] | None) -> tuple[str | None, bool]:
    """解析配置路径与预算估算开关：CLI 参数优先，否则读环境变量。"""
    args = _parse_cli_args(argv)
    return args.config, args.allow_estimate


def _resolve_config_path(argv: list[str] | None) -> str | None:
    return _resolve_cli_args(argv)[0]


def _llm_config_from_mcs(mcs_config: MCSConfig) -> dict:
    """从 ``MCSConfig.plugin_configs`` 反推 ``create_agent`` 的 ``llm_*`` kwargs + ``mcs_config`` 逃逸口。

    扫以 ``_llm`` 结尾且 provider（去后缀）在 ``AGENT_LLM_REGISTRY`` 的键为候选：

    - 0 候选 → ``_McpConfigError``（无 agent 可用 LLM 插件）。
    - 1 候选 → 取它；若与 ``write_llm`` 不同（``write_llm`` 指向不支持的 provider，如
      ``glm_llm`` + ``deepseek_llm``）→ log warning 提示 agent chat 与 write 管线 LLM 不同
      （有意行为：agent 必须 tool-calling 支持，候选唯一无歧义）。
    - >1 候选 → 按 ``write_llm``（完整插件名，如 ``deepseek_llm``）消歧：``write_llm`` 在候选内
      则取，否则 ``_McpConfigError``（列歧义 + 指引把 ``write_llm`` 指向 agent 支持集之一）。

    选 ``write_llm`` 作消歧锚点因它是 ``MCSConfig`` 必填主写 LLM、是用户最显式指定的 LLM；
    agent 的 ``learn`` 经 MCS 写管线用 ``write_llm``，chat 用同一 LLM 保持写读一致。

    字段映射：deepseek/ollama 取 ``model`` / ``api_key``（默认 ``""``）/ ``base_url``；claude
    优先 ``auth_token``（Bearer）、次选 ``api_key``。``base_url=None`` 时 builder 用
    ``DEFAULT_BASE_URLS`` 补；不在此硬编码 provider 默认（保 yaml 自定义 base_url）。
    ollama 标准形状无 ``api_key`` → ``""``，本地无鉴权场景 OK。
    """
    pc = mcs_config.plugin_configs
    candidates = [k for k in pc if k.endswith("_llm") and k[:-4] in AGENT_LLM_REGISTRY]
    if not candidates:
        raise _McpConfigError(
            "MCS yaml 未配 agent 可用的 LLM 插件；mcs_mcp 需 plugin_configs 含 "
            f"{sorted(AGENT_LLM_REGISTRY)} 之一的 _llm 段（如 deepseek_llm）"
        )
    if len(candidates) == 1:
        key = candidates[0]
    else:
        wl = mcs_config.write_llm
        key = wl if wl in candidates else None
        if key is None:
            raise _McpConfigError(
                f"MCS yaml 配了多个 agent 可用 LLM {candidates}，且 write_llm={wl!r} 不在其中——"
                f"无法判断 agent chat 该用哪个。请把 write_llm 指向 {sorted(AGENT_LLM_REGISTRY)} 之一"
            )
    if mcs_config.write_llm and mcs_config.write_llm != key:
        logger.warning(
            "agent chat LLM 取 %s（唯一支持的候选），与 write_llm=%s 不同；"
            "agent 需 tool-calling 支持的 provider，write 管线可用其他",
            key,
            mcs_config.write_llm,
        )
    provider = key[:-4]
    cfg = pc[key] or {}
    model = cfg.get("model")
    if not model:
        raise _McpConfigError(f"LLM 插件 {key!r} 缺 model 字段")
    base_url = cfg.get("base_url")
    if provider == "claude":
        auth_token = cfg.get("auth_token")
        api_key = "" if auth_token else cfg.get("api_key", "")
    else:  # deepseek / ollama
        auth_token = None
        api_key = cfg.get("api_key", "")
    return {
        "llm_provider": provider,
        "llm_model": model,
        "llm_api_key": api_key,
        "llm_base_url": base_url,
        "llm_auth_token": auth_token,
        "mcs_config": mcs_config,  # 逃逸口透传，保 yaml 全部配置不丢（prompt_overrides/token_budget/...）
    }


class MCPServer:
    """持有已构造的 ``MemoryAgent``；``query`` / ``ingest`` 委托 agent。

    工具处理（``run_query`` / ``run_ingest``）是同步阻塞调用（含多轮 LLM），MUST 经
    ``asyncio.to_thread`` offload 出 stdio 事件循环（见 ``build_fastmcp``）。原生 Graph
    用锁串行化写入并维护 Store 关闭状态，本类不自建 executor。
    """

    def __init__(
        self,
        config_path: str,
        *,
        allow_estimate: bool = False,
        allow_learn: bool = True,
        budget: RequestBudget | None = None,
    ) -> None:
        self._config_path = config_path
        self._allow_learn = bool(allow_learn)
        mcs_config = MCSConfig.from_file(config_path)
        sqlite_cfg = mcs_config.plugin_configs.get("sqlite_storage")
        if isinstance(sqlite_cfg, dict) and sqlite_cfg.get("path"):
            raw_db = str(sqlite_cfg["path"])
            if raw_db != ":memory:" and not Path(raw_db).is_absolute():
                sqlite_cfg["path"] = str((Path(config_path).resolve().parent / raw_db).resolve())
        kwargs = _llm_config_from_mcs(mcs_config)  # 早失败（_McpConfigError）
        kwargs["allow_learn"] = self._allow_learn
        if budget is not None:
            kwargs["budget"] = budget
        elif allow_estimate:
            kwargs["budget"] = RequestBudget(strict=False)
        else:
            raise _McpConfigError(
                "strict request budget requires a trusted counter via Python "
                "`MCPServer(..., budget=RequestBudget(counter=...))`, or opt in with "
                "`--allow-estimate` / `MCS_ALLOW_ESTIMATE=1`"
            )
        # create_agent → AgentBuilder.build 直接构造原生 Graph；同步段完成数据库初始化。
        if os.getenv("MCS_EMBEDDING"):
            kwargs["embedding"] = configured_embedding()
        self._agent: MemoryAgent = create_agent(**kwargs)

    @classmethod
    def from_agent(
        cls, agent: MemoryAgent, config_path: str = "", *, allow_learn: bool = True
    ) -> MCPServer:
        """测试注入路径：直接注入已构造的 ``MemoryAgent``，绕过反推 + ``create_agent``。

        生产走 ``__init__(config_path)``（反推 LLM + ``create_agent``），测试走 ``from_agent``
        （注入脚本化 agent）。两路径分离，不污染生产构造签名。
        """
        server = cls.__new__(cls)
        server._config_path = config_path
        server._allow_learn = bool(allow_learn)
        server._agent = agent
        return server

    # === 公共：工具处理（同步阻塞，调用方经 asyncio.to_thread offload） ===

    def run_query(self, query: str) -> str:
        """query 工具处理：``agent.chat`` ReAct 多步探索 → 答复文本（原样透传）。

        调用方 MUST 经 ``asyncio.to_thread`` offload（chat 阻塞、含多轮 LLM）。
        """
        return self._agent.chat(query)

    def run_ingest(self, text: str) -> str:
        """ingest 工具处理：``agent.memory.learn`` 写图（不经 agent ReAct loop）。

        只写默认空间 ``__reality__``：多 universe 未实现，共享工具不暴露 ``work_id``。
        """
        return self._agent.memory.learn(text)

    # === 生命周期 ===

    def shutdown(self) -> None:
        """进程退出调用。MUST 在 ``main`` 同步 finally 调，幂等关闭原生 Graph Store。"""
        if self._agent is not None:
            try:
                self._agent.memory.shutdown()
            except Exception:
                logger.warning("agent memory shutdown raised", exc_info=True)


def build_fastmcp(server: MCPServer) -> Any:
    """用 MCP SDK 构建一个 FastMCP server，注册 query / ingest 工具。

    ``mcp`` 缺失时抛含 ``pip install mcs-core[mcp]`` 指引的 ImportError。工具处理器把每次调用
    ``await asyncio.to_thread`` offload（不阻塞事件循环）；单次异常隔离为错误响应。
    """
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise ImportError(
            "the 'mcp' package is required to run the MCP server. "
            "Install it with: pip install mcs-core[mcp]"
        ) from exc

    mcp_server = FastMCP("mcs-mcp")

    @mcp_server.tool()
    async def query(query: str) -> str:
        """Query the MCS memory graph using the agent ReAct exploration loop (search -> associate -> reason, etc.).

        Replies may cite [id:...] node handles and take multiple LLM turns. Occasional fallback replies
        (e.g., max turns reached) are non-fatal—increase max_turns or use a stronger tool-calling model if needed.
        """
        try:
            return await asyncio.to_thread(server.run_query, query)
        except Exception as exc:  # 单次异常隔离，server 不崩
            logger.warning("query tool failed", exc_info=True)
            return f"[error] query failed: {type(exc).__name__}: {exc}"

    if getattr(server, "_allow_learn", True):

        @mcp_server.tool()
        async def ingest(text: str) -> str:
            """Ingest text into the MCS memory graph (via agent.memory.learn) and return a concise write status summary.

            Extracts concepts into the graph using the MCS ingest pipeline (includes LLM extraction).
            """
            try:
                return await asyncio.to_thread(server.run_ingest, text)
            except Exception as exc:  # 单次异常隔离，server 不崩
                logger.warning("ingest tool failed", exc_info=True)
                return f"[error] ingest failed: {type(exc).__name__}: {exc}"

    return mcp_server


class HostNativeMCPServer:
    """Keyless stdio host-native server exposing the shared native Graph tool contract.

    ``tools`` selects a :data:`HOST_TOOL_TIERS` entry; ``learn`` / ``revise`` follow their own flags.
    """

    def __init__(
        self,
        db_path: str,
        *,
        allow_learn: bool = False,
        allow_revise: bool = False,
        tools: str = DEFAULT_HOST_TOOLS,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        max_tasks: int = 64,
        idle_ttl_seconds: int = 1800,
    ) -> None:
        if tools not in HOST_TOOL_TIERS:
            raise ValueError(f"unknown host tool tier {tools!r}; choose from {sorted(HOST_TOOL_TIERS)}")
        self.db_path = db_path
        self.allow_learn = bool(allow_learn)
        self.allow_revise = bool(allow_revise)
        self.tools = tools
        self.readonly = not (self.allow_learn or self.allow_revise)
        names = HOST_TOOL_TIERS[tools]
        if names is not None and (self.allow_learn or self.allow_revise):
            names = (*names, *(["learn"] if self.allow_learn else []), *(["revise"] if self.allow_revise else []))
        toolset = ToolsetConfig(enabled=list(names)) if names is not None else None
        self.graph = Graph(
            db_path,
            embedding=configured_embedding(),
            llm=None,
            readonly=self.readonly,
            budget=RequestBudget(strict=False),
        )
        self.ingest_sessions = (
            IngestSessionManager(self.graph, max_output_bytes=max_output_bytes)
            if self.allow_learn
            else None
        )
        self.sessions = HostSessionManager(
            self.graph,
            allow_learn=self.allow_learn,
            allow_revise=self.allow_revise,
            tools=toolset,
            max_output_bytes=max_output_bytes,
            max_tasks=max_tasks,
            idle_ttl_seconds=idle_ttl_seconds,
            learn_driver=self.ingest_sessions.handle if self.ingest_sessions else None,
        )

    @property
    def tool_specs(self) -> dict[str, dict[str, Any]]:
        return self.sessions.tool_specs

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.sessions.call_tool(name, arguments)

    def shutdown(self) -> None:
        if self.ingest_sessions is not None:
            self.ingest_sessions.close_all()
        self.sessions.close_all()
        try:
            self.graph.shutdown()
        except Exception:
            logger.warning("host-native graph shutdown raised", exc_info=True)


def _register_raw_tool(mcp_server: Any, tool: Any) -> None:
    """Register a pre-built tool without letting Pydantic rewrite its exact JSON schema.

    ``FastMCP.add_tool`` only accepts plain functions, and the SDK has no public
    entry point for a ready ``Tool`` across the supported ``mcp>=1.0,<2.0`` range.
    Fall back to the tool manager's registry and fail loudly if the SDK moved it,
    instead of breaking somewhere deeper.
    """
    manager = getattr(mcp_server, "_tool_manager", None)
    registry = getattr(manager, "_tools", None)
    if isinstance(registry, dict):
        registry[tool.name] = tool
        return
    raise RuntimeError(
        "The installed 'mcp' package does not expose a tool registry compatible with "
        "--host-native mode; pin a supported mcp 1.x release"
    )


def build_host_native_fastmcp(server: HostNativeMCPServer) -> Any:
    """Build a FastMCP 1.x server preserving exact shared JSON schemas without Pydantic coercion."""
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import TextContent
    except ImportError as exc:
        raise ImportError(
            "the 'mcp' package is required to run the MCP server. "
            "Install it with: pip install mcs-core[mcp]"
        ) from exc

    mcp_server = FastMCP("mcs-mcp-host-native")

    class _RawTool:
        def __init__(self, name: str, description: str, parameters: dict[str, Any]) -> None:
            self.name = name
            self.title = None
            self.description = description
            self.parameters = parameters
            self.output_schema = None
            self.annotations = None
            self.icons = None
            self.meta = None

        async def run(
            self,
            arguments: dict[str, Any],
            context: Any = None,
            convert_result: bool = False,
        ) -> list[Any]:
            try:
                payload = await asyncio.to_thread(server.call_tool, self.name, arguments or {})
            except Exception as exc:
                logger.warning("host-native tool %s failed", self.name, exc_info=True)
                payload = {
                    "status": "error",
                    "tool": self.name,
                    "error": f"[error] {self.name} failed: {type(exc).__name__}: {exc}",
                }
            return [TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))]

    for name, schema in server.tool_specs.items():
        fn_meta = schema["function"]
        _register_raw_tool(
            mcp_server,
            _RawTool(
                name=name,
                description=fn_meta.get("description", ""),
                parameters=fn_meta["parameters"],
            ),
        )
    return mcp_server


def _on_sigterm(signum: Any, frame: Any) -> None:
    """SIGTERM → KeyboardInterrupt，保证 main finally 在强制退出下可达（design D5）。"""
    raise KeyboardInterrupt


def _install_sigterm_handler() -> None:
    """注册 SIGTERM handler（POSIX）。Windows 上 ``signal.SIGTERM`` 有定义、可注册但不会被原生
    发送——注册用 ``try/except`` 包，无害防御。非主线程注册抛 ``ValueError``，同样跳过。"""
    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError):
        pass


def main(argv: list[str] | None = None) -> int:
    """MCP server 入口（stdio）。返回退出码。

    支持两种显式模式：
    - 默认 YAML 模式：``MCS_CONFIG`` / ``--config`` → ``MCPServer``（``query`` / ``ingest``）。
    - 宿主驱动无密钥模式：``--host-native --db PATH`` → ``HostNativeMCPServer``（共享原生工具）。
    配置缺失不会自动切换为宿主模式。
    """
    args = _parse_cli_args(argv)
    if args.host_native:
        if not args.db:
            sys.stderr.write("error: --host-native requires --db PATH.\n")
            return 2
        if args.config:
            sys.stderr.write("error: --host-native cannot be combined with --config.\n")
            return 2
        try:
            import mcp  # noqa: F401
        except ImportError:
            sys.stderr.write(
                "error: the 'mcp' package is required to run the MCP server. "
                "Install it with: pip install mcs-core[mcp]\n"
            )
            return 1
        _install_sigterm_handler()
        host_server: HostNativeMCPServer | None = None
        try:
            host_server = HostNativeMCPServer(
                args.db,
                allow_learn=args.allow_learn,
                allow_revise=args.allow_revise,
                tools=args.tools,
                max_output_bytes=(
                    DEFAULT_MAX_OUTPUT_BYTES
                    if args.max_output_bytes is None
                    else args.max_output_bytes
                ),
                max_tasks=64 if args.max_tasks is None else args.max_tasks,
                idle_ttl_seconds=1800 if args.task_ttl is None else args.task_ttl,
            )
        except Exception as exc:
            sys.stderr.write(f"error: failed to open host-native graph {args.db!r}: {exc}\n")
            return 1
        try:
            mcp_server = build_host_native_fastmcp(host_server)
            mcp_server.run(transport="stdio")
        except KeyboardInterrupt:
            pass
        finally:
            if host_server is not None:
                host_server.shutdown()
        return 0

    config_path = args.config
    allow_estimate = args.allow_estimate
    if not config_path:
        sys.stderr.write(
            "error: no MCS config. Set the MCS_CONFIG env var or pass --config PATH.\n"
        )
        return 2
    if not os.path.isfile(config_path):
        sys.stderr.write(f"error: config file not found: {config_path}\n")
        return 2
    if (
        args.db
        or args.allow_learn
        or args.allow_revise
        or args.tools != DEFAULT_HOST_TOOLS
        or args.max_output_bytes is not None
        or args.max_tasks is not None
        or args.task_ttl is not None
    ):
        sys.stderr.write(
            "error: --db, --allow-learn, --allow-revise, --tools, --max-output-bytes, "
            "--max-tasks and --task-ttl require --host-native.\n"
        )
        return 2

    # mcp 缺失：报含安装指引的错误（早失败）。
    try:
        import mcp  # noqa: F401
    except ImportError:
        sys.stderr.write(
            "error: the 'mcp' package is required to run the MCP server. "
            "Install it with: pip install mcs-core[mcp]\n"
        )
        return 1

    _install_sigterm_handler()

    server: MCPServer | None = None
    try:
        server = MCPServer(
            config_path, allow_estimate=allow_estimate, allow_learn=not args.no_learn
        )  # 反推 + create_agent；失败抛 _McpConfigError 等
    except _McpConfigError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    except Exception as exc:
        sys.stderr.write(f"error: failed to build agent from {config_path!r}: {exc}\n")
        return 1

    try:
        mcp_server = build_fastmcp(server)
        mcp_server.run(transport="stdio")
    except KeyboardInterrupt:
        pass
    finally:
        # MUST 在 main 同步 finally 调（保证 SQLite 关闭、不留 WAL/锁）。
        if server is not None:
            server.shutdown()
    return 0
