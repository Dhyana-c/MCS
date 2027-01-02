"""Safe, idempotent installer for MCS host-native MCP config, lifecycle hooks and bundled Skill."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Any

from mcs.core.graph import Graph
from mcs.core.request_budget import RequestBudget

SKILL_NAME = "mcs-memory"
SERVER_NAME = "mcs"
HOOK_MODULE = "mcs_mcp.hooks"
HOOK_SCRIPT = "mcs-hook"
# Host event -> (CLI event, timeout seconds). Capture runs at Stop: SessionEnd shares a ~1 s budget.
HOOK_EVENTS = {
    "SessionStart": ("session-start", 10),
    "Stop": ("stop", 5),
    "UserPromptSubmit": ("prompt", 5),
}
_CODEX_HOOKS_OFF_RE = re.compile(r"(?ms)^\[features\][^\[]*?^\s*hooks\s*=\s*false\b")
_TOML_HEADER = f"[mcp_servers.{SERVER_NAME}]"
_TOML_BLOCK_RE = re.compile(
    rf"(?ms)^\[mcp_servers\.{re.escape(SERVER_NAME)}\][ \t]*\r?\n.*?(?=^\[|\Z)"
)
_TOML_SUBTABLE_RE = re.compile(
    rf"(?m)^\[mcp_servers\.{re.escape(SERVER_NAME)}\.[^\]]+\][ \t]*\r?$"
)


def load_skill_text() -> str:
    """Read the canonical Skill body from package data (works from wheel or source checkout)."""
    return files("mcs_mcp").joinpath("skills", SKILL_NAME, "SKILL.md").read_text(encoding="utf-8")


def default_project_db(project_dir: Path) -> Path:
    """Place default project databases outside the Git repo under ~/.mcs/projects/<hash>/."""
    resolved = str(project_dir.resolve())
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
    return Path.home() / ".mcs" / "projects" / digest / "memory.db"


def _server_args(
    db_path: Path,
    *,
    allow_learn: bool = False,
    allow_revise: bool = False,
    tools: str = "core",
) -> list[str]:
    args = ["--host-native", "--db", str(db_path.resolve())]
    if allow_learn:
        args.append("--allow-learn")
    if allow_revise:
        args.append("--allow-revise")
    # The default tier stays implicit so configs written before tool tiers existed still match
    # for idempotent re-installs and uninstalls.
    if tools != "core":
        args.extend(["--tools", tools])
    return args


def _expected_command() -> str:
    return shutil.which("mcs-mcp") or sys.executable


def _expected_entry(
    db_path: Path,
    *,
    allow_learn: bool,
    allow_revise: bool,
    tools: str = "core",
) -> dict[str, Any]:
    cmd = _expected_command()
    args = _server_args(db_path, allow_learn=allow_learn, allow_revise=allow_revise, tools=tools)
    if Path(cmd).stem.lower().startswith("python"):
        args = ["-m", "mcs_mcp", *args]
    return {"command": cmd, "args": args}


def _hook_command() -> tuple[str, list[str]]:
    """Prefer the installed console script; otherwise run the module with this interpreter."""
    found = shutil.which(HOOK_SCRIPT)
    return (found, []) if found else (sys.executable, ["-m", HOOK_MODULE])


def _hook_specs(db_path: Path, *, capture: bool = True, recall: bool = False) -> list[dict[str, Any]]:
    """One spec per installed hook event: host ``event``, ``command``, ``args`` and ``timeout``."""
    command, prefix = _hook_command()
    events = ["SessionStart", *(["Stop"] if capture else []), *(["UserPromptSubmit"] if recall else [])]
    specs = []
    for event in events:
        cli_event, timeout = HOOK_EVENTS[event]
        args = [*prefix, cli_event, "--db", str(db_path.resolve())]
        if event == "SessionStart" and not capture:
            args.append("--no-capture")
        if event == "UserPromptSubmit":
            args.append("--recall")
        specs.append({"event": event, "command": command, "args": args, "timeout": timeout})
    return specs


def _claude_handler(spec: dict[str, Any]) -> dict[str, Any]:
    """Claude Code exec form: an executable plus its argument vector, with no shell in between."""
    return {"type": "command", "command": spec["command"], "args": list(spec["args"]), "timeout": spec["timeout"]}


_SAFE_WIN_CMD_RE = re.compile(r"^[A-Za-z0-9_.:\\/\-]+$")


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _codex_handler(spec: dict[str, Any]) -> dict[str, Any]:
    """Codex takes one shell string; avoid leading quotes on Windows so PowerShell and cmd both parse it."""
    cmd = spec["command"]
    args = list(spec["args"])
    if os.name == "nt":
        if _SAFE_WIN_CMD_RE.match(cmd):
            command_str = " ".join([cmd, *(f'"{part}"' for part in args)])
        else:
            inner = " ".join(["&", *(_ps_single_quote(part) for part in (cmd, *args))])
            command_str = f'powershell -NoProfile -Command "{inner}"'
    else:
        command_str = " ".join(f'"{part}"' for part in (cmd, *args))
    return {"type": "command", "command": command_str, "timeout": spec["timeout"]}


def _is_mcs_hook(handler: Any) -> bool:
    """True for a handler that runs the MCS hook entry point, whatever its database or flags."""
    if not isinstance(handler, dict) or handler.get("type") != "command":
        return False
    text = " ".join([str(handler.get("command", "")), *map(str, handler.get("args") or [])])
    return HOOK_MODULE in text or HOOK_SCRIPT in text


def _strip_mcs(groups: list[Any]) -> list[Any]:
    """Drop MCS handlers, and groups left empty by that; every other hook keeps its order."""
    kept: list[Any] = []
    for group in groups:
        handlers = group.get("hooks") if isinstance(group, dict) else None
        if isinstance(handlers, list):
            rest = [h for h in handlers if not _is_mcs_hook(h)]
            if len(rest) != len(handlers):
                if not rest:
                    continue
                group = {**group, "hooks": rest}
        kept.append(group)
    return kept


def _merge_hooks(
    data: dict[str, Any],
    specs: list[dict[str, Any]],
    *,
    uninstall: bool,
    handler: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Return ``data`` holding exactly the requested MCS hook groups (none when uninstalling)."""
    hooks = data.get("hooks")
    if hooks is None:
        hooks = {}
    if not isinstance(hooks, dict):
        raise ValueError("'hooks' must be a JSON object keyed by event name")
    merged: dict[str, Any] = {}
    for event in [*hooks, *(e for e in HOOK_EVENTS if e not in hooks)]:
        groups = hooks.get(event)
        if groups is None:
            groups = []
        elif not isinstance(groups, list):
            raise ValueError(f"'hooks.{event}' must be an array of matcher groups")
        kept = _strip_mcs(groups)
        wanted = [] if uninstall else [handler(s) for s in specs if s["event"] == event]
        if wanted:
            kept.append({"hooks": wanted})
        if kept:
            merged[event] = kept
    updated = {k: v for k, v in data.items() if k != "hooks"}
    if merged:
        updated["hooks"] = merged
    return updated


def _plan_hooks_file(
    path: Path,
    specs: list[dict[str, Any]],
    *,
    uninstall: bool,
    handler: Callable[[dict[str, Any]], dict[str, Any]],
) -> tuple[list[str], list[tuple[str, Path, str | None]]]:
    actions: list[str] = []
    writes: list[tuple[str, Path, str | None]] = []
    if not specs and not path.is_file():
        return actions, writes
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path} must contain a JSON object")
    else:
        data = {}
    updated = _merge_hooks(data, specs, uninstall=uninstall, handler=handler)
    if updated == data:
        if specs:
            actions.append(f"keep {path} (hooks already configured)")
        return actions, writes
    if updated:
        writes.append(("write", path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n"))
    else:
        writes.append(("delete", path, None))
    if specs:
        actions.append(f"update {path} (hooks: {', '.join(s['event'] for s in specs)})")
    elif updated:
        actions.append(f"remove MCS hooks from {path}")
    else:
        actions.append(f"remove {path}")
    return actions, writes


def _toml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _format_toml_block(entry: dict[str, Any]) -> str:
    args_str = ", ".join(_toml_quote(a) for a in entry["args"])
    return f"{_TOML_HEADER}\ncommand = {_toml_quote(entry['command'])}\nargs = [{args_str}]\n"


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _atomic_write_text(path: Path, content: str) -> None:
    """Write text via a same-directory temp file and atomic os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _plan_claude(
    project_dir: Path,
    home_dir: Path,
    entry: dict[str, Any],
    *,
    uninstall: bool,
) -> tuple[list[str], list[tuple[str, Path, str | None]]]:
    actions: list[str] = []
    writes: list[tuple[str, Path, str | None]] = []
    mcp_file = project_dir / ".mcp.json"
    skill_file = home_dir / ".claude" / "skills" / SKILL_NAME / "SKILL.md"

    existing: dict[str, Any] = {}
    if mcp_file.is_file():
        try:
            existing = json.loads(mcp_file.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {mcp_file}: {exc}") from exc
        if not isinstance(existing, dict):
            raise ValueError(f"{mcp_file} must contain a JSON object")
    servers = existing.get("mcpServers")
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise ValueError(f"{mcp_file}: mcpServers must be a JSON object")

    current = servers.get(SERVER_NAME)
    if uninstall:
        if current is not None:
            if current != entry:
                raise ValueError(
                    f"Conflict in {mcp_file}: existing '{SERVER_NAME}' entry does not match MCS installer config"
                )
            servers.pop(SERVER_NAME)
            if servers:
                existing["mcpServers"] = servers
            else:
                existing.pop("mcpServers", None)
            new_text = json.dumps(existing, ensure_ascii=False, indent=2) + "\n"
            actions.append(f"remove '{SERVER_NAME}' from {mcp_file}")
            writes.append(("write", mcp_file, new_text))
        if skill_file.is_file():
            if skill_file.read_text(encoding="utf-8") != load_skill_text():
                raise ValueError(
                    f"Conflict in {skill_file}: existing Skill file does not match MCS bundled content"
                )
            actions.append(f"remove {skill_file}")
            writes.append(("delete", skill_file, None))
        return actions, writes

    if current is not None and current != entry:
        raise ValueError(
            f"Conflict in {mcp_file}: existing '{SERVER_NAME}' entry differs from requested config"
        )
    if current != entry:
        servers[SERVER_NAME] = entry
        existing["mcpServers"] = servers
        new_text = json.dumps(existing, ensure_ascii=False, indent=2) + "\n"
        actions.append(f"update {mcp_file} (add/verify '{SERVER_NAME}')")
        writes.append(("write", mcp_file, new_text))
    else:
        actions.append(f"keep {mcp_file} (already configured)")

    skill_text = load_skill_text()
    if not skill_file.is_file():
        actions.append(f"write {skill_file}")
        writes.append(("write", skill_file, skill_text))
    elif skill_file.read_text(encoding="utf-8") != skill_text:
        backup = skill_file.with_suffix(".md.bak")
        actions.append(f"backup {skill_file} to {backup} and update")
        writes.append(("write", backup, skill_file.read_text(encoding="utf-8")))
        writes.append(("write", skill_file, skill_text))
    else:
        actions.append(f"keep {skill_file} (already up to date)")
    return actions, writes


def _plan_codex(
    project_dir: Path,
    home_dir: Path,
    entry: dict[str, Any],
    *,
    uninstall: bool,
) -> tuple[list[str], list[tuple[str, Path, str | None]]]:
    actions: list[str] = []
    writes: list[tuple[str, Path, str | None]] = []
    # Use project-scoped .codex/config.toml so multiple projects do not conflict globally.
    config_file = project_dir / ".codex" / "config.toml"
    skill_file = home_dir / ".codex" / "skills" / SKILL_NAME / "SKILL.md"

    text = config_file.read_text(encoding="utf-8") if config_file.is_file() else ""
    block = _format_toml_block(entry)
    match = _TOML_BLOCK_RE.search(text)
    if _TOML_SUBTABLE_RE.search(text):
        raise ValueError(
            f"Conflict in {config_file}: existing '[mcp_servers.{SERVER_NAME}.*]' subtable "
            "must be updated or removed manually"
        )

    if uninstall:
        if match:
            found = match.group(0).replace("\r\n", "\n").strip() + "\n"
            if found != block:
                raise ValueError(
                    f"Conflict in {config_file}: existing '{_TOML_HEADER}' block does not match MCS installer config"
                )
            updated = (text[: match.start()] + text[match.end() :]).strip()
            updated = (updated + "\n") if updated else ""
            actions.append(f"remove '{_TOML_HEADER}' from {config_file}")
            writes.append(("write", config_file, updated))
        if skill_file.is_file():
            if skill_file.read_text(encoding="utf-8") != load_skill_text():
                raise ValueError(
                    f"Conflict in {skill_file}: existing Skill file does not match MCS bundled content"
                )
            actions.append(f"remove {skill_file}")
            writes.append(("delete", skill_file, None))
        return actions, writes

    if match:
        found = match.group(0).replace("\r\n", "\n").strip() + "\n"
        if found != block:
            raise ValueError(
                f"Conflict in {config_file}: existing '{_TOML_HEADER}' block differs from requested config"
            )
        actions.append(f"keep {config_file} (already configured)")
    else:
        prefix = (text.rstrip() + "\n\n") if text.strip() else ""
        updated = prefix + block
        actions.append(f"update {config_file} (append '{_TOML_HEADER}')")
        writes.append(("write", config_file, updated))

    skill_text = load_skill_text()
    if not skill_file.is_file():
        actions.append(f"write {skill_file}")
        writes.append(("write", skill_file, skill_text))
    elif skill_file.read_text(encoding="utf-8") != skill_text:
        backup = skill_file.with_suffix(".md.bak")
        actions.append(f"backup {skill_file} to {backup} and update")
        writes.append(("write", backup, skill_file.read_text(encoding="utf-8")))
        writes.append(("write", skill_file, skill_text))
    else:
        actions.append(f"keep {skill_file} (already up to date)")
    return actions, writes


def install_host(
    *,
    host: str = "both",
    project_dir: str | Path | None = None,
    db_path: str | Path | None = None,
    allow_learn: bool = False,
    allow_revise: bool = False,
    tools: str = "core",
    hooks: bool = True,
    capture: bool = True,
    recall: bool = False,
    dry_run: bool = False,
    uninstall: bool = False,
    home_dir: str | Path | None = None,
    entry_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Install, preview, or uninstall MCS host-native MCP config, lifecycle hooks and Skill."""
    if host not in ("claude", "codex", "both"):
        raise ValueError(f"Unsupported host: {host!r}")
    from mcs_mcp.server import HOST_TOOL_TIERS  # Local import keeps `mcs` CLI startup light.

    if tools not in HOST_TOOL_TIERS:
        raise ValueError(f"Unsupported tool tier: {tools!r}; choose from {sorted(HOST_TOOL_TIERS)}")
    project = Path(project_dir or Path.cwd()).resolve()
    home = Path(home_dir or Path.home()).resolve()
    db = Path(db_path).resolve() if db_path else default_project_db(project)
    entry = entry_override or _expected_entry(
        db, allow_learn=allow_learn, allow_revise=allow_revise, tools=tools
    )
    # Uninstalling always strips MCS hooks, whatever the install flags were.
    hook_specs = _hook_specs(db, capture=capture, recall=recall) if hooks and not uninstall else []

    warnings: list[str] = []
    if entry_override is None and shutil.which("mcs-mcp") is None and not uninstall:
        warnings.append(
            f"'mcs-mcp' was not found on PATH; falling back to '{entry['command']} -m mcs_mcp'."
        )
    if not uninstall and any(importlib.util.find_spec(name) is None for name in ("mcp", "yaml")):
        warnings.append('The MCP server needs the mcp and yaml packages: pip install "mcs-core[mcp]".')
    if _is_within(db, project) and not uninstall:
        warnings.append(
            f"Database path {db} is inside the project directory; add it (and *.db-wal/*.db-shm) to .gitignore."
        )

    actions: list[str] = []
    writes: list[tuple[str, Path, str | None]] = []
    targets = ("claude", "codex") if host == "both" else (host,)
    init_db = not uninstall and not db.exists()
    if init_db:
        actions.append(
            f"would initialize empty native database {db}"
            if dry_run
            else f"initialize empty native database {db}"
        )
    if "claude" in targets:
        a, w = _plan_claude(project, home, entry, uninstall=uninstall)
        actions.extend(a)
        writes.extend(w)
        # Local (git-ignored) settings: the hook command embeds a machine-specific database path.
        a, w = _plan_hooks_file(
            project / ".claude" / "settings.local.json", hook_specs, uninstall=uninstall, handler=_claude_handler
        )
        actions.extend(a)
        writes.extend(w)
    if "codex" in targets:
        a, w = _plan_codex(project, home, entry, uninstall=uninstall)
        actions.extend(a)
        writes.extend(w)
        a, w = _plan_hooks_file(
            project / ".codex" / "hooks.json", hook_specs, uninstall=uninstall, handler=_codex_handler
        )
        actions.extend(a)
        writes.extend(w)
        if not uninstall:
            warnings.append(
                f"Mark {project} as a trusted project in Codex so .codex/config.toml is loaded."
            )
        if hook_specs:
            config_file = project / ".codex" / "config.toml"
            if config_file.is_file() and _CODEX_HOOKS_OFF_RE.search(config_file.read_text(encoding="utf-8")):
                warnings.append(
                    f"Codex hooks are disabled in {config_file} (hooks = false); "
                    "MCS hooks stay inactive until you enable them."
                )
            warnings.append(
                "Review the MCS hooks in Codex with /hooks; project hooks only run once trusted."
            )

    if not dry_run:
        if init_db:
            Graph(db, llm=None, readonly=False, budget=RequestBudget(strict=False)).shutdown()
        for op, path, content in writes:
            if op == "write" and content is not None:
                _atomic_write_text(path, content)
            elif op == "delete" and path.is_file():
                path.unlink()
                # Clean up empty skill directory if nothing else lives there.
                if path.parent.name == SKILL_NAME and not any(path.parent.iterdir()):
                    path.parent.rmdir()

    return {
        "host": host,
        "project": str(project),
        "db": str(db),
        "command": entry["command"],
        "hooks": [spec["event"] for spec in hook_specs],
        "dry_run": dry_run,
        "uninstall": uninstall,
        "actions": actions,
        "warnings": warnings,
    }
