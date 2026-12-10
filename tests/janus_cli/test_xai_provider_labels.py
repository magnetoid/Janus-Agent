"""Regression tests for xAI provider label disambiguation."""

from janus_cli.models import provider_label
from janus_cli.providers import get_label


def test_xai_oauth_provider_label_is_not_collapsed_to_api_key_label():
    """The model picker must distinguish xAI API-key and OAuth providers."""
    assert get_label("xai") == "xAI"
    assert get_label("xai-oauth") == "xAI Grok OAuth (SuperGrok / Premium+)"
    assert get_label("grok-oauth") == "xAI Grok OAuth (SuperGrok / Premium+)"


def test_xai_oauth_provider_labels_match_canonical_model_labels():
    """Provider helpers should agree on the OAuth display label."""
    assert get_label("xai-oauth") == provider_label("xai-oauth")


def test_xai_label_does_not_follow_a_catalog_rename(monkeypatch):
    """The label must not change when models.dev renames the provider."""
    from janus_cli import providers

    renamed = providers.ProviderDef(
        id="xai", name="SpaceXSI", transport="openai_chat", api_key_env_vars=("XAI_API_KEY",)
    )
    monkeypatch.setattr(providers, "get_provider", lambda _pid: renamed)
    assert get_label("xai") == "xAI"
