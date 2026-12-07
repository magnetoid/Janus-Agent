"""An isolated eval run borrows the user's Codex sign-in, in memory only."""
import base64
import dataclasses
import io
import json
import os
import sys
import time

import pytest
import yaml

from agent import auxiliary_client, eval_worker
from agent import evals as evals_mod
from agent.eval_worker import prepare_home, run_spec_isolated
from agent.evals import EvalSpec
from janus_cli import auth
from janus_constants import get_janus_home

TOKEN = "codex-access-token-for-tests"
CODEX_CONFIG = {"model": {"default": "m", "provider": "openai-codex"}}
REFRESH = "codex-refresh-token-for-tests"


@pytest.fixture(autouse=True)
def _nothing_lent(monkeypatch):
    monkeypatch.setattr(auth, "_lent_codex_token", "")


def _spec(**kw):
    return EvalSpec(name="t", prompt="p", checks=[{"type": "contains", "value": "ok"}], **kw)


def _sign_in(token=TOKEN):
    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(json.dumps({
        "version": 1,
        "providers": {"openai-codex": {"tokens": {"access_token": token, "refresh_token": REFRESH}}},
    }), encoding="utf-8")


def _run(tmp_path, config, spec=None, **kw):
    """The payload a child got for ``config``, after checking nothing else holds a token."""
    base = tmp_path / "base"
    base.mkdir()
    (base / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    script = tmp_path / "child.py"
    script.write_text(
        "import json, os, sys\n"
        "raw = sys.stdin.read()\n"
        "result = {'payload': json.loads(raw), 'seen': [sys.argv, dict(os.environ)]}\n"
        "open(sys.argv[-1] + '.tmp', 'w').write(json.dumps(result))\n"
        "os.replace(sys.argv[-1] + '.tmp', sys.argv[-1])\n",
        encoding="utf-8",
    )
    home, workspace = prepare_home(base), tmp_path / "ws"
    workspace.mkdir()
    run = run_spec_isolated(spec or _spec(), home=home, workspace=workspace, timeout_s=kw.get("timeout_s", 30),
                            child_argv=[sys.executable, str(script)])
    assert TOKEN not in json.dumps(run["seen"])
    for path in [*home.rglob("*"), *workspace.rglob("*")]:
        assert not path.is_file() or TOKEN.encode() not in path.read_bytes()
    assert REFRESH not in json.dumps(run["payload"])
    return run["payload"]


@pytest.mark.parametrize("config", [
    {"model": {"default": "m", "provider": "openai-codex"}},
    {"model": {"default": "m", "provider": "deepseek"}, "auxiliary": {"compression": {"provider": "openai-codex"}}},
    {"fallback_providers": [{"provider": "openai-codex", "model": "m"}]},
])
def test_the_child_is_lent_the_access_token_over_stdin_only(tmp_path, config):
    _sign_in()
    assert _run(tmp_path, config)["codex_token"] == TOKEN


def test_a_spec_that_names_codex_is_lent_the_token(tmp_path):
    _sign_in()
    payload = _run(tmp_path, {}, _spec(model="m", provider="openai-codex"))
    assert payload["codex_token"] == TOKEN


def test_a_run_that_does_not_use_codex_gets_no_token(tmp_path):
    _sign_in()
    assert "codex_token" not in _run(tmp_path, {"model": {"default": "m", "provider": "deepseek"}})


def test_without_a_sign_in_the_child_still_starts(tmp_path):
    assert "codex_token" not in _run(tmp_path, {"model": {"default": "m", "provider": "openai-codex"}})


@pytest.mark.parametrize("name", ["codex", "OpenAI-Codex", " openai-codex "])
def test_other_spellings_of_codex_count(tmp_path, name):
    _sign_in()
    assert _run(tmp_path, {"model": {"default": "m", "provider": name}})["codex_token"] == TOKEN


def test_codex_named_elsewhere_in_the_config_does_not_count(tmp_path):
    _sign_in()
    config = {"model": {"provider": "deepseek"}, "agent": {"nickname": "codex"}, "skills": ["openai-codex"]}
    assert "codex_token" not in _run(tmp_path, config)


def _jwt(seconds_left):
    claims = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + seconds_left}).encode()).decode().rstrip("=")
    return f"h.{claims}.s"


def test_the_token_is_the_one_a_normal_session_would_use(tmp_path, monkeypatch):
    from janus_cli import runtime_provider

    _sign_in()
    selected = _jwt(3600)  # say, from the pool, where the stored sign-in is rate-limited
    monkeypatch.setattr(runtime_provider, "resolve_runtime_provider",
                        lambda *, requested: {"provider": requested, "api_key": selected})
    assert _run(tmp_path, CODEX_CONFIG)["codex_token"] == selected


def test_a_long_run_does_not_refresh_a_working_token_early(tmp_path, monkeypatch):
    def refresh(*a, **kw):
        raise AssertionError("refreshed")

    monkeypatch.setattr(auth, "_refresh_codex_auth_tokens", refresh)
    monkeypatch.setattr(auth, "refresh_codex_oauth_pure", refresh)
    token = _jwt(1800)
    _sign_in(token)
    before = (get_janus_home() / "auth.json").read_text(encoding="utf-8")
    assert _run(tmp_path, CODEX_CONFIG, timeout_s=5000)["codex_token"] == token
    assert json.loads(before)["providers"] == json.loads(
        (get_janus_home() / "auth.json").read_text(encoding="utf-8"))["providers"]


def test_an_expired_token_is_not_lent(tmp_path, monkeypatch):
    from janus_cli import runtime_provider

    expired = _jwt(-60)
    monkeypatch.setattr(runtime_provider, "resolve_runtime_provider",
                        lambda *, requested: {"provider": requested, "api_key": expired})
    assert "codex_token" not in _run(tmp_path, CODEX_CONFIG)


def test_a_sub_agent_set_to_codex_gets_the_lent_token():
    from types import SimpleNamespace

    from tools.delegate_tool import _resolve_delegation_credentials

    auth.lend_codex_token(TOKEN)
    creds = _resolve_delegation_credentials({"provider": "openai-codex", "model": "m"}, SimpleNamespace())
    assert creds["api_key"] == TOKEN


def test_child_main_lends_the_token_to_its_process_and_writes_it_nowhere(tmp_path, monkeypatch):
    seen = {}

    def runner(spec):
        seen["key"] = auth.resolve_codex_runtime_credentials()["api_key"]
        return {"final_response": "ok", "messages": []}

    monkeypatch.setattr(evals_mod, "_default_agent_runner", runner)
    payload = json.dumps({"spec": dataclasses.asdict(_spec()), "codex_token": TOKEN}).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8"))
    result_path = tmp_path / "result.json"
    eval_worker.child_main([str(result_path)])
    assert seen["key"] == TOKEN
    assert TOKEN not in result_path.read_text(encoding="utf-8")
    assert TOKEN not in json.dumps(dict(os.environ))
    for path in get_janus_home().rglob("*"):
        assert not path.is_file() or TOKEN.encode() not in path.read_bytes()


def test_every_codex_lookup_finds_a_lent_token():
    from janus_cli.runtime_provider import resolve_runtime_provider

    auth.lend_codex_token(TOKEN)
    runtime = resolve_runtime_provider(requested="openai-codex")  # the main model, and sub-agents
    assert (runtime["api_key"], runtime["api_mode"]) == (TOKEN, "codex_responses")
    assert auxiliary_client._read_codex_access_token() == TOKEN  # compression and other side tasks


def test_a_stored_sign_in_comes_before_a_lent_token():
    _sign_in()
    auth.lend_codex_token("lent")
    assert auth.resolve_codex_runtime_credentials()["api_key"] == TOKEN
    assert auxiliary_client._read_codex_access_token() == TOKEN


def test_a_lent_token_cannot_be_refreshed():
    auth.lend_codex_token(TOKEN)
    with pytest.raises(auth.AuthError):
        auth.resolve_codex_runtime_credentials(force_refresh=True)


def test_a_lent_token_that_expired_is_not_used_for_side_tasks():
    auth.lend_codex_token(_jwt(-60))
    assert auxiliary_client._read_codex_access_token() is None
