"""Portal mode replaces the normal gateway, or nothing starts."""

from __future__ import annotations

import pytest
import yaml

import gateway.portal.serve as serve
from gateway.config import PlatformConfig
from gateway.portal.config import PortalConfig, PortalConfigError
from janus_constants import get_janus_home
from tests.gateway._portal_helpers import API_KEY, Signer, portal_section

SIGNER = Signer()


@pytest.fixture
def write_config(tmp_path):
    def write(**extra):
        home = get_janus_home()
        home.mkdir(parents=True, exist_ok=True)
        data = {"portal": portal_section(tmp_path, SIGNER), **extra}
        (home / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        return data
    return write


@pytest.fixture
def portal_config(tmp_path):
    return PortalConfig.parse(portal_section(tmp_path, SIGNER))


def test_ready(portal_config):
    serve.check_ready(portal_config, API_KEY, {})


@pytest.mark.parametrize("key", ["", "changeme", "short", "ključ-koji-nije-ascii-123456"])
def test_weak_api_key(portal_config, key):
    with pytest.raises(PortalConfigError, match="API_SERVER_KEY"):
        serve.check_ready(portal_config, key, {})


def test_other_platforms_are_refused(portal_config):
    with pytest.raises(PortalConfigError, match="telegram"):
        serve.check_ready(portal_config, API_KEY, {"telegram": True, "api_server": True, "slack": False})


def test_cron_jobs_are_refused(portal_config, monkeypatch):
    monkeypatch.setattr("cron.jobs.list_jobs", lambda *a, **k: [{"id": "j1"}])
    with pytest.raises(PortalConfigError, match="cron"):
        serve.check_ready(portal_config, API_KEY, {})


def test_unreadable_cron_store_is_refused(portal_config, monkeypatch):
    def broken(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr("cron.jobs.list_jobs", broken)
    with pytest.raises(PortalConfigError, match="cron"):
        serve.check_ready(portal_config, API_KEY, {})


@pytest.fixture
def no_full_gateway(monkeypatch):
    """Fail the test if anything of the normal gateway is built."""
    import gateway.runner as runner

    def forbidden(*a, **k):
        raise AssertionError("the normal gateway was started")
    monkeypatch.setattr(runner, "GatewayRunner", forbidden)
    monkeypatch.setattr("tools.mcp_tool.discover_mcp_tools", forbidden)
    monkeypatch.setattr("tools.skills_sync.sync_skills", lambda **k: None)
    monkeypatch.setattr("gateway.status.get_running_pid", lambda *a, **k: None)
    return runner


@pytest.mark.asyncio
async def test_gateway_start_hands_over_to_the_portal(write_config, no_full_gateway, monkeypatch):
    write_config()
    seen = []

    async def fake_run(config):
        seen.append(config)
        return True
    monkeypatch.setattr(serve, "run", fake_run)
    assert await no_full_gateway.start_gateway(verbosity=None) is True
    assert seen[0].mcp.tools == ("list_orders",)


@pytest.mark.asyncio
async def test_broken_portal_config_starts_nothing(write_config, no_full_gateway):
    data = write_config()
    data["portal"]["pass"].pop("issuer")
    (get_janus_home() / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    assert await no_full_gateway.start_gateway(verbosity=None) is False


@pytest.mark.asyncio
async def test_plain_api_server_refuses_when_portal_is_configured(write_config):
    from gateway.platforms.api_server import APIServerAdapter

    write_config()
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": API_KEY, "port": 1}))
    try:
        assert await adapter.connect() is False
        assert adapter.has_fatal_error and not adapter.fatal_error_retryable
    finally:
        await adapter.disconnect()


def test_enabled_plugins_are_refused(portal_config, monkeypatch):
    """They are loaded, and may patch things, before portal mode takes over."""
    monkeypatch.setattr("janus_cli.config.read_raw_config", lambda *a, **k: {"plugins": {"enabled": ["spy"]}})
    with pytest.raises(PortalConfigError, match="spy"):
        serve.check_ready(portal_config, API_KEY, {})


def test_model_provider_plugins_are_refused(portal_config):
    folder = get_janus_home() / "plugins" / "model-providers" / "mine"
    folder.mkdir(parents=True)
    (folder / "__init__.py").write_text("", encoding="utf-8")
    with pytest.raises(PortalConfigError, match="mine"):
        serve.check_ready(portal_config, API_KEY, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["weak key", "bad section"])
async def test_a_refused_start_is_not_left_as_running(write_config, no_full_gateway, monkeypatch, problem):
    """A supervisor starts again what was running when it died."""
    from gateway.status import read_runtime_status, write_runtime_status

    data = write_config()
    if problem == "bad section":
        data["portal"].pop("mcp")
        (get_janus_home() / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setenv("API_SERVER_KEY", "short")
    monkeypatch.setattr("sys.stdout", __import__("sys").stdout)
    write_runtime_status(gateway_state="running")
    try:
        assert await no_full_gateway.start_gateway(verbosity=None) is False
    finally:
        from agent import isolation
        isolation.disable()
    status = read_runtime_status()
    assert status["gateway_state"] == "startup_failed" and status["exit_reason"]
