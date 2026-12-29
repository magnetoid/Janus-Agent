"""Portal mode starts only from a complete configuration."""

from __future__ import annotations

import pytest
import yaml

from gateway.portal.config import PortalConfig, PortalConfigError, load_portal_config
from tests.gateway._portal_helpers import Signer, portal_section


@pytest.fixture(scope="module")
def signer():
    return Signer()


def _write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text if isinstance(text, str) else yaml.safe_dump(text), encoding="utf-8")
    return path


def test_complete_section_is_accepted(tmp_path, signer):
    config = PortalConfig.parse(portal_section(tmp_path, signer))
    assert config.mcp.tools == ("list_orders",)
    assert config.limits.concurrent_runs_per_user > 0


@pytest.mark.parametrize("content", [
    None, "", "model: x\n", "portal:\n", "portal:\n  enabled: false\n", "model: [broken\n",
    {"portal": {"enabled": False, "pass": "nonsense"}},
])
def test_off_means_no_portal(tmp_path, content):
    path = tmp_path / "config.yaml"
    if content is not None:
        _write(tmp_path, content)
    assert load_portal_config(path) is None


@pytest.mark.parametrize("content", [
    "portal:\n  enabled: true\nmodel: [broken\n",
    "portal: true\n",
    "portal: [enabled]\n",
    "portal:\n  enabled: 'true'\n",
    "portal:\n  enabled: 1\n",
    "portal:\n  enable: true\n",
    "platforms:\n  api_server:\n    portal:\n      enabled: true\n",
    "platforms:\n  api_server:\n    extra:\n      portal:\n        enabled: true\n",
])
def test_unclear_portal_setting_is_an_error_not_off(tmp_path, content):
    with pytest.raises(PortalConfigError):
        load_portal_config(_write(tmp_path, content))


def _without(section, *path):
    target = section
    for key in path[:-1]:
        target = target[key]
    target.pop(path[-1])
    return section


@pytest.mark.parametrize("path", [
    ("pass",), ("mcp",), ("pass", "issuer"), ("pass", "audience"), ("pass", "algorithms"),
    ("pass", "public_key_files"), ("mcp", "url"), ("mcp", "tools"),
])
def test_missing_setting(tmp_path, signer, path):
    with pytest.raises(PortalConfigError) as caught:
        PortalConfig.parse(_without(portal_section(tmp_path, signer), *path))
    assert path[-1] in str(caught.value)


@pytest.mark.parametrize("sub, change", [
    ("pass", {"algorithms": ["HS256"]}), ("pass", {"algorithms": ["none"]}),
    ("pass", {"algorithms": []}), ("pass", {"algorithms": ["RS256"]}),  # the key is an EC key
    ("pass", {"public_key_files": ["/no/such/file.pem"]}), ("pass", {"issuer": " "}),
    ("pass", {"isuer": "typo"}), ("pass", {"max_lifetime_seconds": 0}),
    ("mcp", {"tools": []}), ("mcp", {"tools": "list_orders"}), ("mcp", {"tools": ["*"]}),
    ("mcp", {"tools": ["a", "a"]}), ("mcp", {"tools": ["bad name"]}),
    ("mcp", {"url": "http://portal.example.com/mcp"}), ("mcp", {"url": "ftp://127.0.0.1/"}),
    ("mcp", {"url": "https://user:pw@portal.example.com/mcp"}), ("mcp", {"headers": {"x": "y"}}),
    ("limits", {"run_seconds": 0}), ("limits", {"run_seconds": True}), ("limits", {"nope": 3}),
])
def test_bad_setting(tmp_path, signer, sub, change):
    section = portal_section(tmp_path, signer)
    section[sub] = {**section.get(sub, {}), **change}
    with pytest.raises(PortalConfigError):
        PortalConfig.parse(section)


def test_private_key_is_refused(tmp_path, signer):
    path = tmp_path / "private.pem"
    path.write_text(signer.private_pem, encoding="utf-8")
    section = portal_section(tmp_path, signer)
    section["pass"]["public_key_files"] = [str(path)]
    with pytest.raises(PortalConfigError) as caught:
        PortalConfig.parse(section)
    assert "private" in str(caught.value).lower()
    assert signer.private_pem.splitlines()[1] not in str(caught.value)


def test_https_portal_is_accepted(tmp_path, signer):
    section = portal_section(tmp_path, signer)
    section["mcp"]["url"] = "https://portal.example.com/mcp"
    assert PortalConfig.parse(section).mcp.url == "https://portal.example.com/mcp"


def test_every_problem_is_reported_at_once(tmp_path, signer):
    section = portal_section(tmp_path, signer)
    section["pass"].pop("issuer")
    section["mcp"].pop("url")
    with pytest.raises(PortalConfigError) as caught:
        PortalConfig.parse(section)
    assert "issuer" in str(caught.value) and "url" in str(caught.value)
