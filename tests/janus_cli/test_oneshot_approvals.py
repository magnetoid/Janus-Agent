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


@pytest.mark.parametrize("argv, expected", [
    (["janus", "-z", "hello"], None),
    (["janus", "--yolo", "-z", "hello"], "1"),
    (["janus", "-z", "hello", "--yolo"], "1"),
])
@pytest.mark.parametrize("launch", ["main", "termux"])
def test_yolo_flag_is_set_before_plugins_load(monkeypatch, launch, argv, expected):
    """tools.approval reads the variable once, at import; a plugin may import it."""
    seen = {}
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(main_mod, "_prepare_agent_startup",
                        lambda args: seen.setdefault("yolo", os.environ.get("JANUS_YOLO_MODE")))
    monkeypatch.setattr(oneshot_mod, "run_oneshot", lambda *a, **k: 0)
    if launch == "termux":
        monkeypatch.setenv("TERMUX_VERSION", "1")
        monkeypatch.delenv("JANUS_TUI", raising=False)
    with pytest.raises(SystemExit):
        main_mod._try_termux_fast_cli_launch() if launch == "termux" else main_mod.main()
    assert seen == {"yolo": expected}


def test_importing_the_cli_does_not_read_the_yolo_setting_early():
    code = "import sys, janus_cli.main; print('tools.approval' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "False", out.stderr
