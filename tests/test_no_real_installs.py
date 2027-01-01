"""Tests never install packages: the result would depend on PyPI and on what ran before.

The commands here could not fetch anything even without the block:
``--no-index`` keeps pip and uv off the network, and the package does not exist.
"""

import subprocess
import sys

import pytest

from tools import lazy_deps

NOTHING = ["--no-index", "janus-test-no-such-package"]


def test_a_missing_optional_package_stays_missing(monkeypatch):
    monkeypatch.setattr(lazy_deps, "feature_missing", lambda feature: ("janus-test-no-such-package==0.0.0",))
    monkeypatch.setattr(lazy_deps, "_venv_pip_install", lambda *a, **k: pytest.fail("tried to install"))

    with pytest.raises(lazy_deps.FeatureUnavailable, match="disabled"):
        lazy_deps.ensure(next(iter(lazy_deps.LAZY_DEPS)), prompt=False)


@pytest.mark.parametrize("cmd", [
    ["uv", "pip", "install", *NOTHING],
    [sys.executable, "-P", "-m", "pip", "install", "--quiet", *NOTHING],
    " ".join(["pip3", "install", *NOTHING]),
])
def test_an_installer_command_is_blocked(cmd):
    with pytest.raises(RuntimeError, match="would install packages"):
        subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, timeout=20)


def test_asking_pip_for_its_version_is_allowed():
    subprocess.run([sys.executable, "-P", "-m", "pip", "--version"], capture_output=True, timeout=20)
