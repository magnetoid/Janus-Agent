"""``janus update`` refreshes the WhatsApp bridge's npm dependencies.

The bridge keeps its own lockfile outside the npm workspaces, and is
installed once on first use. Without this step a Baileys security fix in
that lockfile would never reach an install that already uses WhatsApp.
"""

import subprocess
from pathlib import Path

import pytest

import janus_cli.main as main_mod


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    bridge = tmp_path / "scripts" / "whatsapp-bridge"
    bridge.mkdir(parents=True)
    (bridge / "package-lock.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(main_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(main_mod.shutil, "which", lambda name: "/usr/bin/npm")
    return tmp_path


@pytest.fixture
def installs(monkeypatch):
    """Records the directory of every npm install, and lets them all pass."""
    seen: list[Path] = []

    def fake_install(npm, cwd, *, extra_args=(), capture_output=True):
        seen.append(Path(cwd))
        return subprocess.CompletedProcess([npm], 0, stdout="", stderr="")

    monkeypatch.setattr(main_mod, "_run_npm_install_deterministic", fake_install)
    return seen


def test_installed_bridge_is_refreshed(project, installs):
    bridge = project / "scripts" / "whatsapp-bridge"
    (bridge / "node_modules").mkdir()

    main_mod._update_node_dependencies()

    assert bridge in installs


def test_bridge_that_was_never_installed_is_left_alone(project, installs):
    main_mod._update_node_dependencies()

    assert installs, "the repo root should still be installed"
    assert project / "scripts" / "whatsapp-bridge" not in installs


def test_failed_bridge_install_does_not_stop_the_update(project, monkeypatch, capsys):
    bridge = project / "scripts" / "whatsapp-bridge"
    (bridge / "node_modules").mkdir()

    def fake_install(npm, cwd, *, extra_args=(), capture_output=True):
        code = 1 if Path(cwd) == bridge else 0
        return subprocess.CompletedProcess([npm], code, stdout="", stderr="")

    monkeypatch.setattr(main_mod, "_run_npm_install_deterministic", fake_install)

    main_mod._update_node_dependencies()

    assert "WhatsApp bridge" in capsys.readouterr().out
