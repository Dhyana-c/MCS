# Package Boundaries Specification

## Purpose
Keep runtime dependencies strictly unidirectional so `mcs-core` can be embedded cleanly without pulling in agent, Web, or MCP layers.

## Requirements

### Requirement: Unidirectional Import Graph
- Dependency direction SHALL be strictly `mcs_mcp -> mcs_agent -> mcs`.
- No module inside `mcs/` SHALL import from `mcs_agent`, `mcs_mcp`, or `bench`.
- No module inside `mcs_agent/` SHALL import private (`_`-prefixed) symbols from `mcs`.
- `mcs/__init__.py` SHALL NOT export `create_agent`; callers import `create_agent` from `mcs_agent`.

### Requirement: Shared LLM Layer Ownership
- Shared LLM interfaces, adapters (`OpenAIAgentLLM`, `AnthropicAgentLLM`, `CallableAgentLLM`), trace dataclasses (`TokenUsage`, `MessageSummary`, `LLMCallTrace`), `bounded_chat`, `DEFAULT_BASE_URLS`, `AGENT_LLM_REGISTRY`, and `build_llm` SHALL reside in `mcs/core/llms/`.
- `mcs_agent/llms/` re-exports compatible names without duplicating budget or adapter logic.

### Requirement: Top-Level CLI Routing
- The unified `mcs` console entry point (`mcs = "mcs_cli:main"`) SHALL live at top-level `mcs_cli.py` (`py-modules = ["mcs_cli"]` in `pyproject.toml`), outside `mcs/`.
- `mcs_cli.py` routes `serve` to `mcs_agent.app.run`, `query`/`evaluate` to `mcs_agent.__main__.main`, `doctor` to `mcs.core.doctor`, `revisions` to `mcs.core.graph.Graph` (`Revisions`), `models` to `mcs.core.models`, `install-host` to `mcs_mcp.installer`, and remaining commands to `mcs.__main__.main`.

### Requirement: Automated Boundary Enforcement
- `tests/test_public_facade.py::test_package_dependency_boundaries_are_clean` SHALL fail CI if any forbidden cross-package or private-symbol import is introduced.
