"""The gateway's launchd job is managed in the domain it is loaded in."""
import os
import subprocess
from types import SimpleNamespace

import pytest

import janus_cli.gateway as gateway_cli

pytestmark = pytest.mark.skipif(os.name == "nt", reason="launchd is macOS; needs os.getuid")


class FakeLaunchctl:
    """launchctl with the gateway's job loaded in some domains, and some it can't be loaded into."""

    def __init__(self, loaded=(), refuses=()):
        self.loaded, self.refuses, self.changed = set(loaded), set(refuses), []

    def __call__(self, cmd, check=False, **kwargs):
        assert cmd[0] == "launchctl", cmd
        verb = cmd[1]
        domain = "/".join(next(a for a in cmd[2:] if not a.startswith("-")).split("/")[:2])
        code = 0
        if verb == "bootstrap":
            code = 5 if domain in self.refuses or domain in self.loaded else 0
            if code == 0:
                self.loaded.add(domain)
        elif domain not in self.loaded:
            code = 113
        elif verb == "bootout":
            self.loaded.remove(domain)
        if verb != "print" and code == 0:
            self.changed.append((verb, domain))
        if check and code:
            raise subprocess.CalledProcessError(code, cmd)
        return SimpleNamespace(returncode=code, stdout="", stderr="")


@pytest.fixture
def user():
    return f"user/{os.getuid()}"


@pytest.fixture
def gui():
    return f"gui/{os.getuid()}"


@pytest.fixture
def launchctl(tmp_path, monkeypatch):
    plist = tmp_path / "ai.janus.gateway.plist"
    plist.write_text(gateway_cli.generate_launchd_plist(), encoding="utf-8")
    monkeypatch.setattr(gateway_cli, "get_launchd_plist_path", lambda: plist)
    monkeypatch.setattr(gateway_cli, "_wait_for_gateway_exit", lambda **kw: True)
    monkeypatch.setattr("gateway.status.get_running_pid", lambda **kw: None)
    monkeypatch.setattr(gateway_cli, "_spawn_detached_gateway", lambda: pytest.fail("started a second gateway"))

    def use(**kwargs):
        fake = FakeLaunchctl(**kwargs)
        monkeypatch.setattr(gateway_cli.subprocess, "run", fake)
        return fake

    use.plist = plist
    return use


def test_restart_where_login_loaded_it(launchctl, gui, user):
    """Logging in loads ~/Library/LaunchAgents into gui/<uid>, not user/<uid>."""
    fake = launchctl(loaded=[gui], refuses=[user])
    gateway_cli.launchd_restart()
    assert fake.changed == [("kickstart", gui)]


def test_start_where_login_loaded_it(launchctl, gui):
    fake = launchctl(loaded=[gui])
    gateway_cli.launchd_start()
    assert fake.changed == [("kickstart", gui)]


@pytest.mark.parametrize("stop", ["launchd_stop", "launchd_uninstall"])
def test_stop_unloads_it_where_it_is(launchctl, gui, stop):
    fake = launchctl(loaded=[gui])
    getattr(gateway_cli, stop)()
    assert fake.loaded == set()


def test_a_new_definition_is_loaded_where_the_old_was(launchctl, gui):
    fake = launchctl(loaded=[gui])
    launchctl.plist.write_text("<plist>old</plist>", encoding="utf-8")
    assert gateway_cli.refresh_launchd_plist_if_needed() is True
    assert fake.changed == [("bootout", gui), ("bootstrap", gui)]


@pytest.mark.parametrize("command", ["launchd_start", "launchd_restart"])
def test_a_stopped_job_goes_into_the_domain_that_takes_it(launchctl, gui, user, command):
    fake = launchctl(refuses=[user])
    getattr(gateway_cli, command)()
    assert fake.changed == [("bootstrap", gui), ("kickstart", gui)]


@pytest.mark.parametrize("command", ["launchd_start", "launchd_install"])
def test_a_first_install_goes_into_the_domain_that_takes_it(launchctl, gui, user, command):
    launchctl.plist.unlink()
    fake = launchctl(refuses=[user])
    getattr(gateway_cli, command)()
    assert fake.loaded == {gui}


def test_a_job_in_the_user_domain_stays_there(launchctl, user):
    fake = launchctl(loaded=[user])
    gateway_cli.launchd_restart()
    assert fake.changed == [("kickstart", user)]


@pytest.mark.parametrize("command", ["launchd_start", "launchd_install"])
def test_reinstalling_replaces_the_loaded_job(launchctl, gui, command):
    launchctl.plist.unlink()
    fake = launchctl(loaded=[gui])
    getattr(gateway_cli, command)()
    assert len(fake.loaded) == 1 and fake.changed[0] == ("bootout", gui)
