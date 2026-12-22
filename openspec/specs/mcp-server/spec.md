# MCP Server Specification

## Purpose
Expose MCS over Model Context Protocol stdio transport in two explicit, non-overlapping modes: legacy YAML-configured `MemoryAgent` (`query` / `ingest`) and **experimental** keyless host-native mode (`--host-native --db PATH`) driven directly by the host model (Claude Code, Codex, or any MCP client).

## Requirements

### Requirement: Legacy YAML Mode (`--config` / `MCS_CONFIG`)
- `mcs_mcp/server.py` (`build_fastmcp`) SHALL register two MCP tools via `FastMCP("mcs-mcp")` from `mcp.server.fastmcp` (requiring `mcp>=1.0,<2.0`):
  - `query(query: str) -> str`: offloads `server.run_query` via `asyncio.to_thread`.
  - `ingest(text: str, work_id: str | None = None) -> str`: offloads `server.run_ingest` via `asyncio.to_thread`.
- Tool exceptions SHALL be caught, logged, and returned as `[error] ...` strings without crashing the stdio server.
- Missing configuration SHALL fail fast and MUST NOT silently switch to `--host-native`.

### Requirement: Keyless Host-Native Mode (`--host-native --db PATH`) — Experimental
- `mcs-mcp --host-native --db PATH` SHALL bypass `AgentBuilder` and `MCSConfig`, construct `Graph(path, llm=None, readonly=...)`, and make zero external model/network requests.
- Tool schemas and validation SHALL come from `mcs_agent.graph_tools.build_native_tools` (strict schema-only allowlist; `associate` preserves full one-hop expansion with no `limit`/`offset`; unimplemented multi-`universe`/`work_id` parameters are hidden and rejected).
- When neither `--allow-learn` nor `--allow-revise` is enabled, `Store`/`Graph` SHALL open the existing native SQLite database physically read-only (`mode=ro`, `PRAGMA query_only=ON`), skipping DDL/triggers/`capacity.install` and rejecting missing or legacy databases without modifying files.
- Every call SHALL isolate state by unguessable `task_id` handle; omitting `task_id` SHALL create a new task (never reusing the last task). Oversized atomic neighborhoods SHALL actively split to fit `--max-output-bytes` with `navigation.next_restore`.
- When `--allow-learn` is enabled, `learn` SHALL drive the shared four-stage pipeline (`extract → resolve_entities → resolve_facts → commit`) without holding `Graph.lock` or SQLite write locks while waiting for the host, checking candidate fingerprints and phantom new candidates inside the commit transaction.
- When `--allow-revise` is enabled, `revise` SHALL accept only same-task `read_source` handles, persist `pending` (`M...`) proposals, forbid self-approval, and rely on explicit user-confirmed CLI commands (`mcs revisions list/show/approve/reject/undo`).
- **Experimental status**: Automated unit and offline subprocess stdio roundtrip tests pass; interactive end-to-end verification in live Claude Code and Codex sessions is still pending (Codex CLI not installed on the development machine).

### Requirement: Packaging, Skill & Shutdown
- `mcs_mcp/skills/mcs-memory/SKILL.md` SHALL be packaged via `[tool.setuptools.package-data]` and installed/previewed/uninstalled safely via `mcs install-host`, defaulting project DBs outside Git (`~/.mcs/projects/<hash>/memory.db`).
- `SIGTERM` SHALL be translated to `KeyboardInterrupt` where supported so `finally` cleanup runs cleanly on shutdown.
