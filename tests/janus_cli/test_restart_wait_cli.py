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


# -- janus update restarts every profile's gateway ----------------------


def _profile(tmp_path, name, pid, wait):
    home = tmp_path / name
    home.mkdir()
    (home / "config.yaml").write_text(
        f"agent:\n  restart_wait_for_work: {wait}\n", encoding="utf-8"
    )
    return gateway_cli.ProfileGatewayProcess(profile=name, path=home, pid=pid)


def test_wait_comes_from_the_profile_that_runs_the_gateway(monkeypatch, tmp_path):
    """Not from the profile janus update happens to run in."""
    procs = [_profile(tmp_path, "coder", 11, 900), _profile(tmp_path, "writer", 12, 0)]
    monkeypatch.setattr(gateway_cli, "find_profile_gateway_processes", lambda: procs)
    monkeypatch.setattr(gateway_cli, "_get_restart_wait_for_work", lambda: 60.0)
    assert gateway_cli._restart_wait_for_pid(11) == 900.0
    assert gateway_cli._restart_wait_for_pid(12) == 0.0
    # A gateway no profile claims: the current profile's setting.
    assert gateway_cli._restart_wait_for_pid(99) == 60.0


def test_unreadable_profile_config_means_no_wait(monkeypatch, tmp_path):
    proc = _profile(tmp_path, "coder", 11, 900)
    (proc.path / "config.yaml").write_text("agent: [", encoding="utf-8")
    monkeypatch.setattr(gateway_cli, "find_profile_gateway_processes", lambda: [proc])
    assert gateway_cli._restart_wait_for_pid(11) == 0.0


@pytest.mark.parametrize("exit_timeout,expected", [(1000.0, 1000.0), (45.0, 120.0)])
def test_relauncher_kills_the_old_gateway_only_after_its_time(
    monkeypatch, exit_timeout, expected
):
    spawned = []
    monkeypatch.setattr(
        gateway_cli.subprocess, "Popen", lambda cmd, **kw: spawned.append(cmd)
    )
    assert gateway_cli.launch_detached_profile_gateway_restart(
        "coder", 4321, exit_timeout=exit_timeout
    )
    [cmd] = spawned
    i = cmd.index("4321")
    assert float(cmd[i + 1]) == expected
    assert cmd[i + 2 :] == gateway_cli._gateway_run_args_for_profile("coder")
