"""``janus gateway restart`` with agent.restart_wait_for_work set."""

import pytest

import janus_cli.gateway as gateway_cli


@pytest.fixture
def launchd(monkeypatch):
    calls = {"launchctl": [], "graceful": [], "terminated": []}
    monkeypatch.setattr("gateway.status.get_running_pid", lambda: 4321)
    monkeypatch.setattr(gateway_cli, "_launchd_domain", lambda: "gui/501")
    monkeypatch.setattr(gateway_cli, "get_launchd_label", lambda: "ai.janus.gateway")
    monkeypatch.setattr(gateway_cli, "_get_restart_drain_timeout", lambda: 10.0)
    monkeypatch.setattr(gateway_cli, "_request_gateway_self_restart", lambda pid: False)
    monkeypatch.setattr(gateway_cli, "_wait_for_gateway_exit", lambda **kw: True)
    monkeypatch.setattr(
        gateway_cli, "terminate_pid", lambda pid, force=False: calls["terminated"].append(pid)
    )
    monkeypatch.setattr(
        gateway_cli.subprocess, "run", lambda cmd, **kw: calls["launchctl"].append(cmd)
    )

    def graceful(pid, timeout):
        calls["graceful"].append((pid, timeout))
        return calls.get("exits", True)

    monkeypatch.setattr(gateway_cli, "_graceful_restart_via_sigusr1", graceful)
    return calls


def test_launchd_restart_lets_the_gateway_finish(monkeypatch, launchd):
    monkeypatch.setattr(gateway_cli, "_get_restart_wait_for_work", lambda: 600.0)
    gateway_cli.launchd_restart()
    [(pid, timeout)] = launchd["graceful"]
    assert pid == 4321 and timeout > 610.0
    assert launchd["terminated"] == []
    # launchd may already have started the new copy: -k would kill it.
    assert launchd["launchctl"] == [["launchctl", "kickstart", "gui/501/ai.janus.gateway"]]


def test_launchd_restart_still_forces_a_gateway_that_will_not_go(monkeypatch, launchd):
    monkeypatch.setattr(gateway_cli, "_get_restart_wait_for_work", lambda: 600.0)
    launchd["exits"] = False
    gateway_cli.launchd_restart()
    assert launchd["launchctl"] == [["launchctl", "kickstart", "-k", "gui/501/ai.janus.gateway"]]


def test_launchd_restart_is_unchanged_when_off(monkeypatch, launchd):
    monkeypatch.setattr(gateway_cli, "_get_restart_wait_for_work", lambda: 0.0)
    gateway_cli.launchd_restart()
    assert launchd["graceful"] == [] and launchd["terminated"] == [4321]


@pytest.mark.parametrize("raw,expected", [(900, 900.0), ("bad", 0.0), (-5, 0.0), (None, 0.0)])
def test_wait_is_read_from_config(monkeypatch, raw, expected):
    monkeypatch.setattr(
        gateway_cli, "read_raw_config", lambda: {"agent": {"restart_wait_for_work": raw}}
    )
    assert gateway_cli._get_restart_wait_for_work() == expected
