"""A cron script gets the same scrubbed environment as the terminal tool."""

import pytest

from cron.scheduler import _run_script_file

# Plain labels, not the variable names: the script's output is redacted, and
# a line that looks like NAME=value would be masked.
PRINT_ENV = (
    "import os\n"
    "names = {'provider': 'OPENAI_API_KEY', 'gateway': 'TELEGRAM_BOT_TOKEN',\n"
    "         'own': 'MY_SCRIPT_SETTING', 'home': 'JANUS_HOME'}\n"
    "for label, k in names.items():\n"
    "    print(label, 'present' if os.environ.get(k) else 'absent')\n"
)


@pytest.fixture()
def script(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-for-scripts")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:not-for-scripts")
    monkeypatch.setenv("MY_SCRIPT_SETTING", "hello")
    path = tmp_path / "show_env.py"
    path.write_text(PRINT_ENV, encoding="utf-8")
    return path


def test_provider_and_gateway_secrets_are_not_passed(script):
    ok, out = _run_script_file(script)
    assert ok, out
    assert "provider absent" in out
    assert "gateway absent" in out


def test_other_variables_and_janus_home_still_reach_the_script(script):
    ok, out = _run_script_file(script)
    assert ok, out
    assert "own present" in out
    assert "home present" in out


def test_passthrough_cannot_bring_a_janus_credential_back(script):
    """The real passthrough registry refuses blocklisted names."""
    from tools.env_passthrough import clear_env_passthrough, register_env_passthrough

    register_env_passthrough(["OPENAI_API_KEY", "MY_SCRIPT_SETTING"])
    try:
        ok, out = _run_script_file(script)
    finally:
        clear_env_passthrough()
    assert ok, out
    assert "provider absent" in out
    assert "own present" in out
