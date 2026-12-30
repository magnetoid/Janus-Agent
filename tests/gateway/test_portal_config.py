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


def _load(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return load_portal_config(path)


def test_a_second_portal_section_is_an_error(tmp_path, signer):
    """YAML keeps the last one, which could be 'enabled: false'."""
    text = yaml.safe_dump({"portal": portal_section(tmp_path, signer)})
    with pytest.raises(PortalConfigError, match="twice"):
        _load(tmp_path, text + "portal:\n  enabled: false\n")


def test_a_setting_given_twice_is_an_error(tmp_path, signer):
    text = yaml.safe_dump({"portal": portal_section(tmp_path, signer)})
    with pytest.raises(PortalConfigError, match="twice"):
        _load(tmp_path, text + "  host: 0.0.0.0\n")


@pytest.mark.parametrize("place", [
    lambda s: {"gateway": {"portal": s}}, lambda s: {"platforms": {"portal": s}},
    lambda s: {"api_server": {"portal": s}}, lambda s: {"Portal": s}, lambda s: {"portal_mode": s},
    lambda s: {"agent": {"deep": [{"portal": s}]}}, lambda s: [{"portal": s}],
])
def test_a_misplaced_or_misspelled_section_is_an_error(tmp_path, signer, place):
    with pytest.raises(PortalConfigError):
        _load(tmp_path, yaml.safe_dump(place(portal_section(tmp_path, signer))))


@pytest.mark.parametrize("text", [
    "{model: x, portal: {enabled: true}", "\ufeffportal:\n  enabled: true\n bad: [", 'a: [\n"portal": x',
])
def test_broken_yaml_that_asks_for_portal_mode_is_an_error(tmp_path, text):
    with pytest.raises(PortalConfigError):
        _load(tmp_path, text)


@pytest.mark.parametrize("text", [
    b"model: x  # caf\xe9\n", b"model: [broken\n# portal: see the docs\n",
    b"mcp_servers:\n  portal: {url: 'https://x.example/mcp', enabled: true}\n",
    b"a: 1\na: 2\n", b"portal:\n  enabled: false\n",
])
def test_files_that_do_not_ask_for_portal_mode_mean_off(tmp_path, text):
    assert _load(tmp_path, text) is None


def test_undecodable_file_that_asks_for_portal_mode_is_an_error(tmp_path):
    with pytest.raises(PortalConfigError):
        _load(tmp_path, b"# caf\xe9\nportal:\n  enabled: true\n")


def test_a_saved_config_has_no_portal_section_of_its_own():
    from janus_cli.config import DEFAULT_CONFIG
    assert "portal" not in DEFAULT_CONFIG


def test_a_section_that_lost_its_indent_is_an_error(tmp_path, signer):
    text = "portal:\n" + yaml.safe_dump(portal_section(tmp_path, signer))
    with pytest.raises(PortalConfigError):
        _load(tmp_path, text)


@pytest.mark.parametrize("text", [
    "portal_mode: true", "Portal: true", "portal.enabled: true", "gateway:\n  portal: true",
])
def test_a_misspelled_switch_is_an_error(tmp_path, text):
    with pytest.raises(PortalConfigError):
        _load(tmp_path, text)


@pytest.mark.parametrize("text", ["portal_mode: false", "gateway:\n  portal: false"])
def test_a_misspelled_switch_that_is_off_means_off(tmp_path, text):
    assert _load(tmp_path, text) is None


BROKEN = "model: {default: m"


@pytest.mark.parametrize("broken", [
    BROKEN, "? portal\n: {enabled: true}\nmodel: [x", "!!str portal:\n  enabled: true\nmodel: [x"])
def test_a_broken_file_is_an_error_when_the_last_good_copy_asks_for_portal_mode(tmp_path, signer, broken):
    """The normal loaders would go on with that copy."""
    (tmp_path / "config.yaml.last-good").write_text(
        yaml.safe_dump({"portal": portal_section(tmp_path, signer)}), encoding="utf-8")
    with pytest.raises(PortalConfigError):
        _load(tmp_path, broken)


@pytest.mark.parametrize("broken", [
    "mcp_servers:\n  portal: {url: x}\nmodel: [broken", "# modes: gateway, portal: later\nmodel: [broken", BROKEN])
def test_a_broken_file_that_never_asked_for_portal_mode_means_off(tmp_path, broken):
    (tmp_path / "config.yaml.last-good").write_text("mcp_servers:\n  portal: {url: x}\n", encoding="utf-8")
    assert _load(tmp_path, broken) is None


@pytest.mark.parametrize("broken", [
    "model:\n  default: m\n portal:\n   enabled: true\n", "model:\n  default: m\n\tportal:\n   enabled: true\n",
    "{portal: {enabled: true}, model: [x", " portal:\n   enabled: true\n  model: [x",
    "mcp_servers:\n  portal: {url: x}\n portal:\n  enabled: true\n",
])
def test_an_old_copy_without_portal_does_not_overrule_the_broken_file(tmp_path, broken):
    (tmp_path / "config.yaml.last-good").write_text("mcp_servers:\n  portal: {url: x}\n", encoding="utf-8")
    with pytest.raises(PortalConfigError):
        _load(tmp_path, broken)


def test_an_impossible_date_does_not_stop_a_normal_gateway(tmp_path):
    """PyYAML raises a plain ValueError for it."""
    assert _load(tmp_path, "note: 2026-02-30\n") is None
    with pytest.raises(PortalConfigError):
        _load(tmp_path, "note: 2026-02-30\nportal:\n  enabled: true\n")


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-8-sig"])
def test_a_windows_file_that_starts_with_portal_is_an_error(tmp_path, encoding):
    with pytest.raises(PortalConfigError):
        _load(tmp_path, "portal:\n  enabled: true\n".encode(encoding))
