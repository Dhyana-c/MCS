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

    # dry-run does not modify disk or create default DB.
    db_file = tmp_path / "home_mcs" / "proj.db"
    plan = install_host(
        host="claude", project_dir=project, home_dir=home, db_path=db_file, dry_run=True
    )
    assert plan["dry_run"] is True
    assert not db_file.exists()
    assert default_project_db(project).name == "memory.db"
    assert "other" in json.loads(mcp_file.read_text(encoding="utf-8"))["mcpServers"]
    assert not (home / ".claude" / "skills" / SKILL_NAME / "SKILL.md").exists()

    # Install initializes empty native DB in missing parent dir, preserves sibling MCP servers.
    entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(db_file)]}
    install_host(
        host="claude", project_dir=project, home_dir=home, db_path=db_file, entry_override=entry
    )
    assert db_file.is_file()
    from mcs.core.graph import Graph

    ro = Graph(db_file, llm=None, readonly=True)
    ro.shutdown()
    data = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert "other" in data["mcpServers"] and data["mcpServers"]["mcs"] == entry
    assert (home / ".claude" / "skills" / SKILL_NAME / "SKILL.md").is_file()

    # Re-running is idempotent.
    again = install_host(
        host="claude", project_dir=project, home_dir=home, db_path=db_file, entry_override=entry
    )
    assert any("already configured" in a for a in again["actions"])

    # Conflict detection refuses to overwrite a different mcs entry.
    bad_entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", "other.db"]}
    with pytest.raises(ValueError, match="Conflict"):
        install_host(
            host="claude",
            project_dir=project,
            home_dir=home,
            db_path=db_file,
            entry_override=bad_entry,
        )

    # Uninstall removes only mcs and Skill, preserving sibling server and DB.
    install_host(
        host="claude",
        project_dir=project,
        home_dir=home,
        db_path=db_file,
        uninstall=True,
        entry_override=entry,
    )
    assert db_file.is_file()
    after = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert list(after["mcpServers"]) == ["other"]
    assert not (home / ".claude" / "skills" / SKILL_NAME / "SKILL.md").exists()


def test_codex_installer_project_isolation_siblings_and_gitignore_warning(tmp_path: Path):
    project_a = tmp_path / "proj_a"
    project_b = tmp_path / "proj_b"
    home = tmp_path / "home"
    (project_a / ".codex").mkdir(parents=True)
    project_b.mkdir(parents=True)
    cfg_a = project_a / ".codex" / "config.toml"
    cfg_a.write_text('[mcp_servers.keepme]\ncommand = "keep"\nargs = []\n', encoding="utf-8")

    db_a = project_a / ".mcs" / "memory.db"
    db_b = tmp_path / "dbs" / "b" / "memory.db"
    entry_a = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(db_a)]}
    entry_b = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(db_b)]}

    report_a = install_host(
        host="codex",
        project_dir=project_a,
        home_dir=home,
        db_path=db_a,
        entry_override=entry_a,
    )
    assert any(".gitignore" in w for w in report_a["warnings"])
    assert any("trusted project" in w for w in report_a["warnings"])
    content_a = cfg_a.read_text(encoding="utf-8")
    assert "[mcp_servers.keepme]" in content_a and "[mcp_servers.mcs]" in content_a
    assert (home / ".codex" / "skills" / SKILL_NAME / "SKILL.md").is_file()

    # Installing a second project writes its own .codex/config.toml with zero conflict.
    install_host(
        host="codex",
        project_dir=project_b,
        home_dir=home,
        db_path=db_b,
        entry_override=entry_b,
    )
    cfg_b = project_b / ".codex" / "config.toml"
    assert str(db_b).replace("\\", "\\\\") in cfg_b.read_text(encoding="utf-8")
    assert str(db_a).replace("\\", "\\\\") in cfg_a.read_text(encoding="utf-8")

    # Conflict within the SAME project still refuses overwrite.
    with pytest.raises(ValueError, match="Conflict"):
        install_host(
            host="codex",
            project_dir=project_a,
            home_dir=home,
            db_path=db_a,
            entry_override={"command": "other", "args": []},
        )

    # Uninstall project_a restores sibling config cleanly without affecting project_b.
    install_host(
        host="codex",
        project_dir=project_a,
        home_dir=home,
        db_path=db_a,
        uninstall=True,
        entry_override=entry_a,
    )
    final_a = cfg_a.read_text(encoding="utf-8")
    assert "[mcp_servers.keepme]" in final_a and "[mcp_servers.mcs]" not in final_a
    assert cfg_b.is_file()
    assert not (home / ".codex" / "skills" / SKILL_NAME / "SKILL.md").exists()


def test_pyproject_packages_skill():
    pyproject = Path("pyproject.toml").read_text(encoding="utf-8")
    assert 'mcs_mcp = ["skills/**"]' in pyproject
    assert Path("mcs_mcp/skills/mcs-memory/SKILL.md").is_file()


def test_installer_protects_modified_skill_on_uninstall_and_backs_up_on_install(tmp_path):
    project = tmp_path / "proj"
    home = tmp_path / "home"
    db_file = tmp_path / "memory.db"
    project.mkdir()
    home.mkdir()
    entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(db_file.resolve())]}
    skill_file = home / ".claude" / "skills" / SKILL_NAME / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("# custom user skill\n", encoding="utf-8")

    # Uninstall refuses to delete a modified SKILL.md.
    with pytest.raises(ValueError, match="Conflict"):
        install_host(
            host="claude",
            project_dir=project,
            home_dir=home,
            db_path=db_file,
            uninstall=True,
            entry_override=entry,
        )
    assert skill_file.read_text(encoding="utf-8") == "# custom user skill\n"

    # Install backs up the custom Skill before replacing it.
    install_host(
        host="claude",
        project_dir=project,
        home_dir=home,
        db_path=db_file,
        entry_override=entry,
    )
    assert skill_file.with_suffix(".md.bak").read_text(encoding="utf-8") == "# custom user skill\n"
    assert skill_file.read_text(encoding="utf-8") == load_skill_text()


def test_codex_installer_refuses_subtable_and_warns_on_missing_cli(tmp_path: Path, monkeypatch):
    import mcs_mcp.installer as installer_mod

    project = tmp_path / "proj"
    home = tmp_path / "home"
    (project / ".codex").mkdir(parents=True)
    cfg = project / ".codex" / "config.toml"
    cfg.write_text(
        '[mcp_servers.mcs]\ncommand = "mcs-mcp"\nargs = []\n\n'
        '[mcp_servers.mcs.env]\nFOO = "bar"\n',
        encoding="utf-8",
    )
    db_file = tmp_path / "mem.db"
    entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(db_file)]}
    with pytest.raises(ValueError, match="subtable"):
        install_host(
            host="codex",
            project_dir=project,
            home_dir=home,
            db_path=db_file,
            entry_override=entry,
        )

    monkeypatch.setattr(installer_mod.shutil, "which", lambda name: None)
    clean_proj = tmp_path / "clean_proj"
    clean_proj.mkdir()
    report = install_host(
        host="claude", project_dir=clean_proj, home_dir=home, db_path=db_file, dry_run=True
    )
    assert any("falling back" in w for w in report["warnings"])
    assert report["command"]
