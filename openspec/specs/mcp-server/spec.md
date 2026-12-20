# MCP Server Specification (v0.2.1)

## Purpose
Expose `MemoryAgent` over Model Context Protocol stdio transport with strict error isolation and clean shutdown.

## Requirements

### Requirement: Tools & FastMCP Compatibility
- `mcs_mcp/server.py` (`build_fastmcp`) SHALL register two MCP tools via `FastMCP("mcs-mcp")` from `mcp.server.fastmcp` (requiring `mcp>=1.0,<2.0`):
  - `query(query: str) -> str`: offloads `server.run_query` via `asyncio.to_thread`.
  - `ingest(text: str, work_id: str | None = None) -> str`: offloads `server.run_ingest` via `asyncio.to_thread`.
- Tool exceptions SHALL be caught, logged, and returned as `[error] ...` strings without crashing the stdio server.

### Requirement: Configuration, Budget & Shutdown
- `mcs-mcp` (`mcs_mcp.server:main`) SHALL resolve configuration from `--config` or `MCS_CONFIG`, enforce explicit `--allow-estimate` opt-in when no exact counter is provided, and fail fast with a non-zero exit code on missing config, missing `mcp`, or invalid setup.
- `SIGTERM` SHALL be translated to `KeyboardInterrupt` where supported so `finally` cleanup runs cleanly on shutdown.
