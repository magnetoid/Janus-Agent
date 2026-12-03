"""``janus update`` must tell clones of the official repo from forks.

The repo was renamed from magnetoid/janus to magnetoid/Janus-Agent.  A clone
of either name tracks the official repo.  Treating one as a fork makes
``janus update`` offer to add the official repo as an "upstream" remote.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from janus_cli import banner
from janus_cli.main import OFFICIAL_REPO_URL, _is_fork

_REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/magnetoid/Janus-Agent.git",
        "https://github.com/magnetoid/Janus-Agent",
        "https://github.com/magnetoid/Janus-Agent/",
        "git@github.com:magnetoid/Janus-Agent.git",
        # GitHub owner and repo names are case-insensitive.
        "https://github.com/magnetoid/janus-agent.git",
    ],
)
def test_clones_of_the_current_repo_are_not_forks(origin):
    assert _is_fork(origin) is False


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/magnetoid/janus.git",
        "git@github.com:magnetoid/janus.git",
        "https://github.com/magnetoid/janus",
    ],
)
def test_clones_made_before_the_rename_are_not_forks(origin):
    assert _is_fork(origin) is False


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/someone/Janus-Agent.git",
        "git@github.com:someone/janus.git",
        "https://github.com/magnetoid/Janus-Agent-fork.git",
    ],
)
def test_other_repos_are_forks(origin):
    assert _is_fork(origin) is True


def _shell_assignment(path: Path, pattern: str) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    assert match, f"{pattern!r} not found in {path}"
    return match.group(1)


def test_every_place_that_clones_or_polls_the_repo_names_the_same_url():
    install_sh = _shell_assignment(
        _REPO / "scripts" / "install.sh", r'^REPO_URL_HTTPS="([^"]+)"'
    )
    install_ps1 = _shell_assignment(
        _REPO / "scripts" / "install.ps1", r'^\$RepoUrlHttps = "([^"]+)"'
    )
    assert {install_sh, install_ps1, banner._UPSTREAM_REPO_URL} == {OFFICIAL_REPO_URL}
