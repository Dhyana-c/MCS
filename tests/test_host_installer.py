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


def test_installer_tool_tier_flag_keeps_default_config_unchanged(tmp_path: Path):
    from mcs_mcp.installer import _server_args

    db = tmp_path / "m.db"
    # The default tier stays implicit so pre-tier configs still match on reinstall/uninstall.
    assert _server_args(db) == ["--host-native", "--db", str(db.resolve())]
    assert _server_args(db, tools="full")[-2:] == ["--tools", "full"]
    with pytest.raises(ValueError, match="tool tier"):
        install_host(
            host="claude",
            project_dir=tmp_path,
            home_dir=tmp_path,
            db_path=db,
            tools="huge",
            dry_run=True,
        )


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


def test_installer_writes_idempotent_hooks_and_removes_only_its_own(tmp_path, monkeypatch):
    import sys

    import mcs_mcp.installer as installer_mod

    # No console script on PATH: hooks fall back to "python -m mcs_mcp.hooks", which is deterministic.
    monkeypatch.setattr(installer_mod.shutil, "which", lambda name: None)
    project, home = tmp_path / "proj", tmp_path / "home"
    db = tmp_path / "memory.db"
    project.mkdir()
    home.mkdir()
    entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(db.resolve())]}
    foreign = {"matcher": "startup", "hooks": [{"type": "command", "command": "echo", "args": ["hi"]}]}
    stale = {
        "matcher": "Bash",
        "hooks": [
            {"type": "command", "command": "echo keep"},
            {"type": "command", "command": "mcs-hook", "args": ["stop", "--db", "old.db"]},
        ],
    }
    claude_file = project / ".claude" / "settings.local.json"
    claude_file.parent.mkdir(parents=True)
    claude_file.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash"]},
                "hooks": {"SessionStart": [foreign], "PreToolUse": [stale]},
            }
        ),
        encoding="utf-8",
    )
    codex_file = project / ".codex" / "hooks.json"
    codex_file.parent.mkdir(parents=True)
    foreign_codex = {
        "description": "workspace hooks",
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}]},
    }
    codex_file.write_text(json.dumps(foreign_codex), encoding="utf-8")

    def install(**flags):
        return install_host(
            host="both", project_dir=project, home_dir=home, db_path=db, entry_override=entry, **flags
        )

    def load(path):
        return json.loads(path.read_text(encoding="utf-8"))

    report = install()
    assert report["hooks"] == ["SessionStart", "Stop"]
    assert any("hooks: SessionStart, Stop" in a for a in report["actions"])
    data = load(claude_file)
    assert data["permissions"] == {"allow": ["Bash"]}
    assert data["hooks"]["SessionStart"][0] == foreign
    assert data["hooks"]["SessionStart"][1]["hooks"] == [
        {
            "type": "command",
            "command": sys.executable,
            "args": ["-m", "mcs_mcp.hooks", "session-start", "--db", str(db.resolve())],
            "timeout": 10,
        }
    ]
    assert data["hooks"]["Stop"][0]["hooks"][0]["args"][2] == "stop"
    assert data["hooks"]["PreToolUse"] == [{"matcher": "Bash", "hooks": [{"command": "echo keep", "type": "command"}]}]
    codex = load(codex_file)
    assert codex["description"] == "workspace hooks"
    assert codex["hooks"]["Stop"][0] == {"hooks": [{"type": "command", "command": "echo stop"}]}
    expected_stop = installer_mod._codex_handler(
        {"command": sys.executable, "args": ["-m", "mcs_mcp.hooks", "stop", "--db", str(db.resolve())], "timeout": 5}
    )
    assert codex["hooks"]["Stop"][1]["hooks"][0] == expected_stop
    assert "mcs_mcp.hooks" in expected_stop["command"]
    assert any("/hooks" in w for w in report["warnings"])

    # On Windows, safe executables stay unquoted and paths with spaces wrap cleanly for PowerShell & cmd.
    if sys.platform == "win32":
        spaced = installer_mod._codex_handler(
            {"command": r"C:\Program Files\Python\python.exe", "args": ["-m", "mcs_mcp.hooks", "stop"], "timeout": 5}
        )["command"]
        assert spaced.startswith('powershell -NoProfile -Command "& ')
        assert not expected_stop["command"].startswith('"')

    # Re-running is idempotent and leaves both files byte-identical.
    snapshot = (claude_file.read_bytes(), codex_file.read_bytes())
    again = install()
    assert sum("hooks already configured" in a for a in again["actions"]) == 2
    assert snapshot == (claude_file.read_bytes(), codex_file.read_bytes())

    install(recall=True)
    claude_hooks, codex_hooks = load(claude_file)["hooks"], load(codex_file)["hooks"]
    assert {"SessionStart", "Stop", "UserPromptSubmit"} <= set(claude_hooks)
    assert claude_hooks["UserPromptSubmit"][0]["hooks"][0]["args"][-1] == "--recall"
    assert codex_hooks["UserPromptSubmit"][0]["hooks"][0]["command"].endswith('--recall"')

    install(capture=False, recall=False)
    claude_hooks = load(claude_file)["hooks"]
    assert "Stop" not in claude_hooks and "UserPromptSubmit" not in claude_hooks
    assert claude_hooks["SessionStart"][-1]["hooks"][0]["args"][-1] == "--no-capture"

    # A later install without hooks removes the MCS hooks it wrote earlier.
    install(hooks=False)
    assert load(claude_file)["hooks"] == {
        "SessionStart": [foreign],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"command": "echo keep", "type": "command"}]}],
    }
    assert load(codex_file) == foreign_codex

    # Uninstall keeps every foreign hook and setting.
    install()
    report = install_host(
        host="both",
        project_dir=project,
        home_dir=home,
        db_path=db,
        entry_override=entry,
        uninstall=True,
    )
    assert report["hooks"] == []
    assert load(claude_file) == {
        "permissions": {"allow": ["Bash"]},
        "hooks": {
            "SessionStart": [foreign],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"command": "echo keep", "type": "command"}]}],
        },
    }
    assert load(codex_file) == foreign_codex


def test_uninstall_removes_hook_files_that_only_held_mcs_hooks(tmp_path, monkeypatch):
    import mcs_mcp.installer as installer_mod

    monkeypatch.setattr(installer_mod.shutil, "which", lambda name: None)
    project, home = tmp_path / "proj", tmp_path / "home"
    db = tmp_path / "memory.db"
    project.mkdir()
    home.mkdir()
    entry = {"command": "mcs-mcp", "args": ["--host-native", "--db", str(db.resolve())]}
    kwargs = dict(host="both", project_dir=project, home_dir=home, db_path=db, entry_override=entry)

    assert install_host(**kwargs, dry_run=True)["hooks"] == ["SessionStart", "Stop"]
    assert not (project / ".claude").exists() and not (project / ".codex" / "hooks.json").exists()

    install_host(**kwargs)
    claude_file = project / ".claude" / "settings.local.json"
    codex_file = project / ".codex" / "hooks.json"
    assert claude_file.is_file() and codex_file.is_file()
    assert not (project / ".claude" / "settings.json").exists()  # shared settings stay untouched

    install_host(**kwargs, uninstall=True)
    assert not claude_file.exists() and not codex_file.exists()


def test_hook_flags_reach_the_cli(tmp_path, monkeypatch, capsys):
    import mcs_cli

    # The CLI has no home override: point "~" at a temp dir so the real Skill folder is never touched.
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    project, home = tmp_path / "proj", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    db = tmp_path / "memory.db"
    base = ["--host", "claude", "--project", str(project), "--db", str(db)]
    settings = project / ".claude" / "settings.local.json"

    assert mcs_cli._run_install_host([*base, "--dry-run", "--no-capture", "--recall"]) == 0
    assert "hooks=SessionStart,UserPromptSubmit" in capsys.readouterr().out
    assert not settings.exists()

    assert mcs_cli._run_install_host([*base, "--no-hooks"]) == 0
    assert "hooks=off" in capsys.readouterr().out and not settings.exists()

    assert mcs_cli._run_install_host([*base]) == 0
    assert "hooks=SessionStart,Stop" in capsys.readouterr().out
    assert sorted(json.loads(settings.read_text(encoding="utf-8"))["hooks"]) == ["SessionStart", "Stop"]
    assert (tmp_path / ".claude" / "skills" / SKILL_NAME / "SKILL.md").is_file()


def test_installer_warns_about_missing_mcp_extra_and_disabled_codex_hooks(tmp_path, monkeypatch):
    import importlib.util

    project, home = tmp_path / "proj", tmp_path / "home"
    (project / ".codex").mkdir(parents=True)
    (project / ".codex" / "config.toml").write_text("[features]\nhooks = false\n", encoding="utf-8")
    home.mkdir()
    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, package=None: None if name in ("mcp", "yaml") else real(name, package),
    )
    report = install_host(
        host="codex",
        project_dir=project,
        home_dir=home,
        db_path=tmp_path / "memory.db",
        entry_override={"command": "mcs-mcp", "args": []},
        dry_run=True,
    )
    assert any("mcs-core[mcp]" in w for w in report["warnings"])
    assert any("hooks = false" in w for w in report["warnings"])


def test_invalid_hook_settings_are_reported_and_left_alone(tmp_path):
    project, home = tmp_path / "proj", tmp_path / "home"
    settings = project / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{not json", encoding="utf-8")
    home.mkdir()
    with pytest.raises(ValueError, match="Invalid JSON"):
        install_host(
            host="claude",
            project_dir=project,
            home_dir=home,
            db_path=tmp_path / "memory.db",
            entry_override={"command": "mcs-mcp", "args": []},
        )
    assert settings.read_text(encoding="utf-8") == "{not json"
