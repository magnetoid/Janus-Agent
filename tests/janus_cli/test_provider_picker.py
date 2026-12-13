"""``janus model``: what the provider menu shows and which setup it starts.

The menu itself and the setup of each provider are replaced; everything
between them is the real ``select_provider_and_model``.
"""
import pytest

import janus_cli.main as cli_main
from janus_cli.auth import AuthError
from janus_cli.config import get_env_value, load_config, save_config, save_env_value
from janus_cli.models import CANONICAL_PROVIDERS, PROVIDER_GROUPS, provider_group_for_slug

ACTIVE = "← currently active"


class _Picker:
    """Answers the menus in turn and records what was shown and started."""

    def __init__(self):
        self.menus = []  # (labels, default index) of every menu shown
        self.started = []  # (flow name, args, kwargs)

    def run(self, *answers, args=None):
        left = list(answers)

        def choose(labels, *, default=0):
            self.menus.append((list(labels), default))
            answer = left.pop(0)
            if answer is None or isinstance(answer, int):
                return answer
            return next(i for i, label in enumerate(labels) if label.startswith(answer))

        cli_main._prompt_provider_choice = choose
        cli_main.select_provider_and_model(args=args)
        assert not left, "fewer menus than expected"
        return self

    @property
    def flows(self):
        return [name for name, _args, _kwargs in self.started]


@pytest.fixture
def picker(tmp_path, monkeypatch):
    monkeypatch.setenv("JANUS_HOME", str(tmp_path))
    for key in ("OPENROUTER_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_KEY", "JANUS_INFERENCE_PROVIDER"):
        monkeypatch.delenv(key, raising=False)
    made = _Picker()
    monkeypatch.setattr(cli_main, "_prompt_provider_choice", None)  # put back after the test

    def record(name):
        return lambda *args, **kwargs: made.started.append((name, args, kwargs))

    for name in [n for n in vars(cli_main) if n.startswith("_model_flow_")]:
        monkeypatch.setattr(cli_main, name, record(name))
    for name in ("_remove_custom_provider", "_aux_config_menu"):
        monkeypatch.setattr(cli_main, name, record(name))
    return made


def _configure(**values):
    config = load_config()
    config.update(values)
    save_config(config)


def _label(slug):
    from janus_cli.models import _PROVIDER_LABELS

    group = provider_group_for_slug(slug)
    if group:
        return [PROVIDER_GROUPS[group][0], PROVIDER_GROUPS[group][2].index(slug)]
    return [next(p.tui_desc for p in CANONICAL_PROVIDERS if p.slug == slug) or _PROVIDER_LABELS[slug]]


@pytest.mark.parametrize("slug", [p.slug for p in CANONICAL_PROVIDERS])
def test_every_provider_in_the_menu_starts_one_setup(picker, slug):
    picker.run(*_label(slug))
    assert len(picker.started) == 1, f"{slug}: {picker.flows}"


@pytest.mark.parametrize("slug, flow", [
    ("openrouter", "_model_flow_openrouter"),
    ("openai-codex", "_model_flow_openai_codex"),
    ("xai-oauth", "_model_flow_xai_oauth"),
    ("minimax-oauth", "_model_flow_minimax_oauth"),
    ("qwen-oauth", "_model_flow_qwen_oauth"),
    ("google-gemini-cli", "_model_flow_google_gemini_cli"),
    ("copilot", "_model_flow_copilot"),
    ("copilot-acp", "_model_flow_copilot_acp"),
    ("anthropic", "_model_flow_anthropic"),
    ("kimi-coding", "_model_flow_kimi"),
    ("stepfun", "_model_flow_stepfun"),
    ("bedrock", "_model_flow_bedrock"),
    ("azure-foundry", "_model_flow_azure_foundry"),
])
def test_provider_with_its_own_setup(picker, slug, flow):
    picker.run(*_label(slug))
    assert picker.flows == [flow]


def test_provider_with_an_api_key_gets_the_shared_setup(picker):
    _configure(model={"default": "some-model", "provider": "openrouter"})
    picker.run(*_label("deepseek"))
    [(flow, args, _kwargs)] = picker.started
    assert flow == "_model_flow_api_key_provider"
    assert args[1:] == ("deepseek", "some-model")


@pytest.mark.parametrize("slug", ["xai-oauth", "minimax-oauth"])
def test_command_line_options_reach_the_sign_in(picker, slug):
    options = object()
    picker.run(*_label(slug), args=options)
    assert picker.started[0][2] == {"args": options}


def test_active_provider_is_marked_and_preselected(picker, capsys):
    _configure(model={"default": "some-model", "provider": "anthropic"})
    picker.run("Leave unchanged")
    labels, default = picker.menus[0]
    assert [i for i, label in enumerate(labels) if ACTIVE in label] == [default]
    assert labels[default].startswith(_label("anthropic")[0])
    out = capsys.readouterr().out
    assert "Current model:    some-model" in out
    assert "No change." in out
    assert not picker.started


def test_active_provider_in_a_group_marks_the_group_and_its_row(picker):
    _configure(model={"default": "some-model", "provider": "xai-oauth"})
    group, position = _label("xai-oauth")
    picker.run(group, None)
    (labels, default), (members, member_default) = picker.menus
    assert labels[default].startswith(group) and ACTIVE in labels[default]
    assert member_default == position
    assert len(members) == len(PROVIDER_GROUPS["xai"][2])
    assert not picker.started


@pytest.mark.parametrize("answers", [[None], ["Leave unchanged"], ["OpenAI", None]])
def test_leaving_a_menu_changes_nothing(picker, capsys, answers):
    _configure(model={"default": "some-model", "provider": "anthropic"})
    save_env_value("OPENAI_BASE_URL", "http://localhost:1/v1")
    before = load_config()
    picker.run(*answers)
    assert "No change." in capsys.readouterr().out
    assert not picker.started
    assert load_config() == before
    assert get_env_value("OPENAI_BASE_URL") == "http://localhost:1/v1"


def test_provider_from_the_environment_is_used_when_none_is_saved(picker, monkeypatch, capsys):
    monkeypatch.setenv("JANUS_INFERENCE_PROVIDER", "anthropic")
    _configure(model="plain-name")
    picker.run("Leave unchanged")
    labels, default = picker.menus[0]
    assert labels[default].startswith(_label("anthropic")[0])


def test_unknown_provider_is_reported_and_detected_instead(picker, monkeypatch, capsys):
    monkeypatch.setattr("janus_cli.auth.resolve_provider", lambda name: "openrouter")
    _configure(model={"default": "some-model", "provider": "no-such-provider"})
    picker.run("Leave unchanged")
    out = capsys.readouterr().out
    assert "Unknown provider 'no-such-provider'" in out
    labels, default = picker.menus[0]
    assert labels[default].startswith(_label("openrouter")[0])


def test_first_row_is_preselected_when_nothing_is_set_up(picker, monkeypatch, capsys):
    def nothing(name):
        raise AuthError("no provider")

    monkeypatch.setattr("janus_cli.auth.resolve_provider", nothing)
    _configure(model={"default": "", "provider": "auto"})
    picker.run("Leave unchanged")
    out = capsys.readouterr().out
    assert "no provider" in out
    assert "Active provider:  none" in out
    assert "Current model:    (not set)" in out
    labels, default = picker.menus[0]
    assert default == 0
    assert not any(ACTIVE in label for label in labels)


def test_own_openai_address_counts_as_a_custom_endpoint(picker, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:1/v1")
    _configure(model={"default": "some-model", "provider": "openrouter"})
    picker.run("Leave unchanged")
    labels, default = picker.menus[0]
    assert labels[default].startswith(_label("custom")[0])
    assert "Active provider:  Custom endpoint" in capsys.readouterr().out


def test_custom_endpoint(picker):
    picker.run("Custom endpoint")
    assert picker.flows == ["_model_flow_custom"]


def test_auxiliary_models(picker):
    picker.run("Configure auxiliary models")
    assert picker.flows == ["_aux_config_menu"]


def test_saved_provider_is_listed_and_can_be_removed(picker):
    picker.run("Leave unchanged")
    assert not any(label.startswith("Remove a saved") for label in picker.menus[0][0])

    _configure(custom_providers=[{"name": "My Box", "base_url": "http://localhost:8080/v1", "model": "qwen"}])
    picker.run("Remove a saved custom provider")
    assert "My Box (localhost:8080/v1) — qwen" in picker.menus[1][0]
    assert picker.flows == ["_remove_custom_provider"]


def test_saved_provider_is_active_when_its_address_is_in_use(picker, capsys):
    _configure(
        model={"default": "qwen", "provider": "custom", "base_url": "http://LOCALHOST:8080/v1/"},
        custom_providers=[
            {"name": "Other", "base_url": "http://localhost:9090/v1"},
            {"name": "My Box", "base_url": "http://localhost:8080/v1"},
        ],
    )
    picker.run("My Box")
    labels, default = picker.menus[0]
    assert labels[default].startswith("My Box") and ACTIVE in labels[default]
    assert "Active provider:  My Box" in capsys.readouterr().out
    [(flow, args, _kwargs)] = picker.started
    assert flow == "_model_flow_named_custom"
    assert args[1]["base_url"] == "http://localhost:8080/v1"


def test_saved_provider_keeps_references_to_variables(picker, monkeypatch):
    monkeypatch.setenv("MY_BOX_KEY", "value-of-the-key")
    monkeypatch.setenv("MY_BOX_URL", "http://localhost:8080/v1")
    _configure(
        custom_providers=[{"name": "My Box", "base_url": "${MY_BOX_URL}", "api_key": "${MY_BOX_KEY}"}],
        providers={"my-lab": {"name": "My Lab", "base_url": "${MY_BOX_URL}", "api_key": "${MY_BOX_KEY}"}},
    )
    picker.run("My Box").run("My Lab")
    assert picker.flows == ["_model_flow_named_custom"] * 2
    for _flow, args, _kwargs in picker.started:
        assert args[1]["api_key_ref"] == "${MY_BOX_KEY}"
        assert args[1]["base_url_ref"] == "${MY_BOX_URL}"
        assert args[1]["base_url"] == "http://localhost:8080/v1"


def test_malformed_saved_providers_are_skipped(picker):
    _configure(
        custom_providers=["not a provider", {"name": "", "base_url": "http://a/v1"}, {"name": "No address"}],
        providers={"broken": "not a provider"},
    )
    picker.run("Leave unchanged")
    assert not any("No address" in label or "http://a" in label for label in picker.menus[0][0])


@pytest.mark.parametrize("answers, cleared", [
    (["OpenRouter"], True),
    (["Custom endpoint"], False),
    (["Remove a saved custom provider"], False),
    (["My Box"], False),
])
def test_old_openai_address_is_cleared_only_for_a_named_provider(picker, monkeypatch, answers, cleared):
    calls = []
    monkeypatch.setattr(cli_main, "_clear_stale_openai_base_url", lambda: calls.append(1))
    _configure(custom_providers=[{"name": "My Box", "base_url": "http://localhost:8080/v1"}])
    if answers == ["OpenRouter"]:
        answers = _label("openrouter")
    picker.run(*answers)
    assert bool(calls) is cleared
