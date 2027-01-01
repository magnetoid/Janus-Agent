"""A release bumps the version everywhere, and commits every file it bumped.

One version lives in several files. A file the release script forgets drifts
(the desktop app sat at 0.15.1 while Janus was 0.18.0), and a stale ``uv.lock``
makes ``uv sync --locked`` refuse the release.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _release():
    spec = importlib.util.spec_from_file_location("_release_under_test", REPO / "scripts" / "release.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _versions(root: Path) -> dict[str, str]:
    def find(path: str, pattern: str) -> str:
        match = re.search(pattern, (root / path).read_text(encoding="utf-8"), re.MULTILINE)
        assert match, path
        return match.group(1)

    def load(path: str) -> dict:
        return json.loads((root / path).read_text(encoding="utf-8"))

    return {
        "janus_cli/__init__.py": find("janus_cli/__init__.py", r'^__version__ = "([^"]+)"'),
        "pyproject.toml": find("pyproject.toml", r'^version = "([^"]+)"'),
        "uv.lock": find("uv.lock", r'^name = "janus-agent"\nversion = "([^"]+)"'),
        "acp_registry/agent.json": load("acp_registry/agent.json")["version"],
        "blob-app.json": load("blob-app.json")["version"],
        "apps/desktop/package.json": load("apps/desktop/package.json")["version"],
        "package-lock.json": load("package-lock.json")["packages"]["apps/desktop"]["version"],
    }


def test_every_file_carries_the_same_version():
    versions = _versions(REPO)
    assert len(set(versions.values())) == 1, versions


@pytest.fixture
def release_in_copy(monkeypatch, tmp_path):
    for name in _versions(REPO):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / name, tmp_path / name)
    module = _release()
    for constant in ("VERSION_FILE", "PYPROJECT_FILE", "ACP_REGISTRY_MANIFEST"):
        monkeypatch.setattr(module, constant, tmp_path / getattr(module, constant).relative_to(REPO))
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    return module, tmp_path


def test_bump_reaches_every_file_and_reports_it(release_in_copy):
    module, root = release_in_copy
    before = {name: (root / name).read_text(encoding="utf-8") for name in _versions(root)}

    changed = module.update_version_files("99.1.2", "2099.1.2")

    assert set(_versions(root).values()) == {"99.1.2"}
    # main() stages exactly what is returned, so nothing bumped may be missing.
    rewritten = {name for name, text in before.items() if (root / name).read_text(encoding="utf-8") != text}
    assert {path.relative_to(root).as_posix() for path in changed} == rewritten


def test_bump_leaves_other_versions_in_the_lock_files_alone(release_in_copy):
    module, root = release_in_copy
    before = {name: (root / name).read_text(encoding="utf-8").splitlines() for name in ("uv.lock", "package-lock.json")}

    module.update_version_files("99.1.2", "2099.1.2")

    for name, lines in before.items():
        after = (root / name).read_text(encoding="utf-8").splitlines()
        assert len(after) == len(lines)
        assert sum(a != b for a, b in zip(after, lines)) == 1, name
