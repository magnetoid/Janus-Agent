"""OpenRouter's image API."""
import base64

import pytest

import plugins.image_gen.openrouter as openrouter
from agent.image_gen_provider import image_model


class Answer:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.ok, self.text = body, status, status < 400, "text"

    def json(self):
        if self.body is None:
            raise ValueError
        return self.body

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(openrouter, "_key", lambda: "k")
    monkeypatch.setattr(openrouter, "_listed", (0.0, []))
    return openrouter.OpenRouterImageGenProvider()


def test_an_image_is_saved(provider, monkeypatch):
    sent = []
    body = {"data": [{"b64_json": base64.b64encode(b"img").decode(), "media_type": "image/jpeg"}]}
    monkeypatch.setattr(openrouter.requests, "post", lambda url, **kw: sent.append((url, kw)) or Answer(body))
    with image_model("maker/new"):
        out = provider.generate("a cat", "portrait")
    assert out["success"] and out["model"] == "maker/new" and out["image"].endswith(".jpg")
    with open(out["image"], "rb") as handle:
        assert handle.read() == b"img"
    url, kw = sent[0]
    assert url.endswith("/api/v1/images") and kw["headers"]["Authorization"] == "Bearer k"
    assert kw["json"] == {"model": "maker/new", "prompt": "a cat", "aspect_ratio": "9:16"}


@pytest.mark.parametrize("answer, text", [
    (Answer({"error": {"message": "no credits"}}, 402), "no credits"),
    (Answer(None, 502), "502"),
    (Answer({"data": []}), "no image"),
    (Answer({"data": [{"b64_json": "x", "media_type": "text/html"}]}), "unknown image type"),
])
def test_failures_are_told(provider, monkeypatch, answer, text):
    monkeypatch.setattr(openrouter.requests, "post", lambda *_a, **_k: answer)
    out = provider.generate("a cat")
    assert not out["success"] and text in out["error"]


def test_no_key_no_request(provider, monkeypatch):
    monkeypatch.setattr(openrouter, "_key", lambda: "")
    monkeypatch.setattr(openrouter.requests, "post", lambda *_a, **_k: pytest.fail("sent"))
    assert not provider.is_available() and provider.generate("a cat")["error_type"] == "missing_api_key"


def test_models_that_only_edit_are_left_out(provider, monkeypatch):
    body = {"data": [{"id": "a/draws", "supported_parameters": {"aspect_ratio": {}}},
                     {"id": "b/edits", "supported_parameters": {"input_references": {}}}]}
    monkeypatch.setattr(openrouter.requests, "get", lambda *_a, **_k: Answer(body))
    assert [m["id"] for m in provider.list_models()] == ["a/draws"]


def test_the_list_still_has_models_when_offline(provider, monkeypatch):
    monkeypatch.setattr(openrouter.requests, "get", lambda *_a, **_k: Answer(None, 500))
    assert provider.list_models()
