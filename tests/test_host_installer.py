"""Tests for the bundled canonical Skill and host MCP installer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcs_mcp.installer import SKILL_NAME, default_project_db, install_host, load_skill_text


def test_bundled_skill_loads_from_package_resources():
    text = load_skill_text()
    assert "name: mcs-memory" in text
    assert "resolve_entities" in text
    assert "mcs revisions approve" in text


def test_claude_installer_dry_run_idempotent_conflict_and_uninstall(tmp_path: Path):
    project = tmp_path / "proj"
    home = tmp_path / "home"
    project.mkdir()
    home.mkdir()
    mcp_file = project / ".mcp.json"
    mcp_file.write_text(
        json.dumps({"mcpServers": {"other": {"command": "other-mcp", "args": []}}}),
        encoding="utf-8",
    )

    # dry-run does not modify disk.
    plan = install_host(host="claude", project_dir=project, home_dir=home, dry_run=True)
    assert plan["dry_run"] is True
    assert Path(plan["db"]) == default_project_db(project)
    assert "other" in json.loads(mcp_file.read_text(encoding="utf-8"))["mcpServers"]
    assert not (home / ".claude" / "skills" / SKILL_NAME / "SKILL.md").exists()

    # Install preserves sibling MCP servers and writes canonical Skill.
    entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(default_project_db(project))]}
    install_host(host="claude", project_dir=project, home_dir=home, entry_override=entry)
    data = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert "other" in data["mcpServers"] and data["mcpServers"]["mcs"] == entry
    assert (home / ".claude" / "skills" / SKILL_NAME / "SKILL.md").is_file()

    # Re-running is idempotent.
    again = install_host(host="claude", project_dir=project, home_dir=home, entry_override=entry)
    assert any("already configured" in a for a in again["actions"])

    # Conflict detection refuses to overwrite a different mcs entry.
    bad_entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", "other.db"]}
    with pytest.raises(ValueError, match="Conflict"):
        install_host(host="claude", project_dir=project, home_dir=home, entry_override=bad_entry)

    # Uninstall removes only mcs and Skill, preserving sibling server.
    install_host(
        host="claude", project_dir=project, home_dir=home, uninstall=True, entry_override=entry
    )
    after = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert list(after["mcpServers"]) == ["other"]
    assert not (home / ".claude" / "skills" / SKILL_NAME / "SKILL.md").exists()


def test_codex_installer_preserves_siblings_and_warns_in_repo_db(tmp_path: Path):
    project = tmp_path / "proj"
    home = tmp_path / "home"
    project.mkdir()
    (home / ".codex").mkdir(parents=True)
    cfg = home / ".codex" / "config.toml"
    cfg.write_text('[mcp_servers.keepme]\ncommand = "keep"\nargs = []\n', encoding="utf-8")

    in_repo_db = project / ".mcs" / "memory.db"
    entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(in_repo_db)]}
    report = install_host(
        host="codex",
        project_dir=project,
        home_dir=home,
        db_path=in_repo_db,
        entry_override=entry,
    )
    assert any(".gitignore" in w for w in report["warnings"])
    content = cfg.read_text(encoding="utf-8")
    assert "[mcp_servers.keepme]" in content and "[mcp_servers.mcs]" in content
    assert (home / ".codex" / "skills" / SKILL_NAME / "SKILL.md").is_file()

    # Conflict refuses overwrite.
    with pytest.raises(ValueError, match="Conflict"):
        install_host(
            host="codex",
            project_dir=project,
            home_dir=home,
            db_path=in_repo_db,
            entry_override={"command": "other", "args": []},
        )

    # Uninstall restores sibling config cleanly.
    install_host(
        host="codex",
        project_dir=project,
        home_dir=home,
        db_path=in_repo_db,
        uninstall=True,
        entry_override=entry,
    )
    final = cfg.read_text(encoding="utf-8")
    assert "[mcp_servers.keepme]" in final and "[mcp_servers.mcs]" not in final
    assert not (home / ".codex" / "skills" / SKILL_NAME / "SKILL.md").exists()


def test_pyproject_packages_skill():
    pyproject = Path("pyproject.toml").read_text(encoding="utf-8")
    assert 'mcs_mcp = ["skills/**"]' in pyproject
    assert Path("mcs_mcp/skills/mcs-memory/SKILL.md").is_file()
