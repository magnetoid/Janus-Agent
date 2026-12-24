"""``janus -z`` follows the approval policy; only ``--yolo`` bypasses it."""

import os
import subprocess
import sys

import pytest

import janus_cli.main as main_mod
import janus_cli.oneshot as oneshot_mod


@pytest.fixture(autouse=True)
def _restore_env(monkeypatch):
    # setenv first, so monkeypatch puts back whatever the code under test sets.
    for name in ("JANUS_YOLO_MODE", "JANUS_ACCEPT_HOOKS"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def test_run_oneshot_does_not_turn_yolo_on(monkeypatch, capsys):
    seen = {}

    def fake_agent(*_args, **_kwargs):
        seen["yolo"] = os.environ.get("JANUS_YOLO_MODE")
        return {"final_response": "ok", "completed": True}

    monkeypatch.setattr(oneshot_mod, "_run_agent", fake_agent)
    assert oneshot_mod.run_oneshot("hello") == 0
    assert seen == {"yolo": None}


# Runs the real main() up to the point where the agent would start, and reports
# the approval state that is in force there.
_PROBE = """
import sys, types
import janus_cli.main as main_mod, janus_cli.oneshot as oneshot_mod

def report(*_args, **_kwargs):
    from tools import approval
    print("bypass:", approval._YOLO_MODE_FROZEN)
    raise SystemExit(0)

oneshot_mod.run_oneshot = report
main_mod._has_any_provider_configured = lambda: True  # no setup wizard on a clean machine
fake_cli = types.ModuleType("cli")
fake_cli.main = report
sys.modules["cli"] = fake_cli
sys.argv = ["janus", *sys.argv[1:]]
main_mod.main()
"""


@pytest.mark.parametrize("argv, bypass", [
    (["-z", "hello"], False),
    (["--yolo", "-z", "hello"], True),
    (["-z", "hello", "--yolo"], True),
    (["--yolo", "chat", "-q", "hello"], True),
    (["chat", "-q", "hello", "--yolo"], True),
    (["chat", "-q", "hello"], False),
])
def test_yolo_flag_is_in_force_when_the_agent_starts(argv, bypass):
    """tools.approval freezes the setting at import, which startup triggers early."""
    out = subprocess.run([sys.executable, "-c", _PROBE, *argv],
                         capture_output=True, text=True, timeout=60)
    assert f"bypass: {bypass}" in out.stdout, out.stderr


@pytest.mark.parametrize("argv, wanted", [
    (["--yolo"], True),
    (["-m", "gpt-test", "--yolo", "chat"], True),
    (["--yolo", "gateway", "run"], False),
    (["send", "--yolo"], False),
    (["chat", "--", "--yolo"], False),
])
def test_yolo_flag_counts_only_for_agent_runs(monkeypatch, argv, wanted):
    monkeypatch.setattr(sys, "argv", ["janus", *argv])
    assert main_mod._yolo_flag_given() is wanted
