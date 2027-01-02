"""Which providers answer: refused ones go off and come back by themselves."""
import json
import time
from types import SimpleNamespace

import pytest

import tools.ask_model_tool as tool
from agent import autonomy_guard, model_calls, model_health


class Refused(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status_code = status


NO_MONEY = Refused(402, "Insufficient Balance")
BAD_KEY = Refused(401, "invalid api key")
OLD_MODEL = Refused(400, "The requested model 'a1' has been deprecated and is no longer available.")
BUSY = Refused(503, "overloaded")


@pytest.fixture
def world(monkeypatch):
    """Provider "a" has two models, "b" and "c" one. ``answers`` maps a model to its error."""
    settings = {"enabled": True, "max_per_hour": 0, "check_hours": 24}
    answers: dict = {}
    asked = []

    def call(_task, **kw):
        asked.append(kw["model"])
        if error := answers.get(kw["model"]):
            raise error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="OK"))], usage=None, model=kw["model"])

    monkeypatch.setattr("janus_cli.config.load_config", lambda *a, **k: {"model_calls": settings})
    monkeypatch.setattr(model_calls, "_text_models", lambda: [
        {"provider": "a", "models": ["a1", "a2"]}, {"provider": "b", "models": ["b1"]},
        {"provider": "xai-oauth", "models": ["c1"]}])
    monkeypatch.setattr(model_calls, "_image_models", lambda: [{"provider": "xai", "models": ["pic"]}])
    monkeypatch.setattr("agent.auxiliary_client.call_llm", call)
    return SimpleNamespace(settings=settings, answers=answers, asked=asked)


def _providers():
    return [row["provider"] for row in model_calls.available()["text"]]


@pytest.mark.parametrize("error, why", [(NO_MONEY, model_health.NO_CREDIT), (BAD_KEY, model_health.REFUSED)])
def test_a_dead_key_is_off_until_it_answers(world, error, why):
    world.answers["b1"] = error
    assert model_health.check()["off"] == {"b": why}
    assert "b" not in _providers() and "b:b1" not in model_calls.summary("text")
    world.asked.clear()
    assert why in json.loads(tool._ask_model({"model": "b:b1", "prompt": "x"}))["error"]
    assert not world.asked
    world.answers.clear()
    assert model_health.check()["off"] == {} and "b" in _providers()


def test_trouble_on_the_way_changes_nothing(world):
    world.answers["b1"] = BUSY
    assert model_health.check()["off"] == {}
    world.answers["b1"] = BAD_KEY
    model_health.check()
    world.answers["b1"] = BUSY
    assert "b" in model_health.check()["off"]


def test_a_dropped_model_does_not_take_its_provider_with_it(world):
    world.answers["a1"] = OLD_MODEL
    now = model_health.check()
    assert now["off"] == {} and list(now["gone"]) == ["a:a1"]
    assert model_calls.available()["text"][0]["models"] == ["a2"]
    world.asked.clear()
    model_health.check()
    assert "a1" not in world.asked
    world.answers.clear()
    assert model_health.check(every_model=True)["gone"] == {}


def test_a_provider_that_refuses_all_its_models_is_off(world):
    world.answers.update(a1=OLD_MODEL, a2=OLD_MODEL)
    assert model_health.check()["off"] == {"a": model_health.NO_MODELS}
    world.answers.clear()
    assert model_health.check()["off"] == {} and model_calls.available()["text"][0]["provider"] == "a"


def test_copilots_two_apis_do_not_share_a_client(monkeypatch):
    from agent import auxiliary_client as ac

    monkeypatch.setattr(ac, "_client_cache", {})
    monkeypatch.setattr(ac, "_peek_pool_entry", lambda *_a: None)
    monkeypatch.setattr(ac, "resolve_provider_client", lambda _p, model, *_a, **_k: (f"client for {model}", model))
    clients = [ac._get_cached_client("copilot", m)[0] for m in ("gpt-5.4", "gpt-4.1", "gpt-4o")]
    assert clients == ["client for gpt-5.4", "client for gpt-4.1", "client for gpt-4.1"]


def test_images_follow_the_login_they_share(world):
    world.answers["c1"] = BAD_KEY
    model_health.check()
    assert model_calls.available()["image"] == [] and model_calls.image_rows() == []


def test_a_failed_call_switches_it_off_at_once(world):
    world.answers["b1"] = NO_MONEY
    assert "did not answer" in json.loads(tool._ask_model({"model": "b:b1", "prompt": "x"}))["error"]
    assert "b" in model_health.state()["off"]
    world.answers.clear()
    assert json.loads(tool._list_models({"check": True}))["switched_off"] == {}


def test_a_refused_model_can_be_asked_again_by_name(world):
    """Its provider works, so no check asks it again; the user may have gained access."""
    world.answers["a1"] = OLD_MODEL
    model_health.check()
    world.answers.clear()
    assert "answer" in json.loads(tool._ask_model({"model": "a:a1", "prompt": "x"}))
    assert model_health.state()["gone"] == {}


def test_every_question_of_a_check_counts(world, monkeypatch):
    monkeypatch.setattr(model_calls, "_calls", type(model_calls._calls)())
    world.settings["max_per_hour"] = 2
    world.answers["b1"] = BAD_KEY
    model_health.check()  # the owner's own check has no limit
    world.asked.clear()
    out = json.loads(tool._list_models({"check": True}))
    assert len(world.asked) == 2 and "limit" in out["check_stopped"]
    assert "b" in out["switched_off"]


# ── by itself ────────────────────────────────────────────────────────────


def test_the_owner_hears_the_first_time_and_when_it_changes(world, monkeypatch):
    told = []

    def tell(text):
        told.append(text)
        return True

    assert model_health.maybe_check(tell)
    assert "a1" in told[0] and "xai images: pic" in told[0]
    assert not model_health.maybe_check(tell) and len(told) == 1
    day = time.time() + 90_000
    monkeypatch.setattr(model_health.time, "time", lambda: day)
    assert model_health.maybe_check(tell) and len(told) == 1
    world.answers["b1"] = NO_MONEY
    monkeypatch.setattr(model_health.time, "time", lambda: day + 90_000)
    assert model_health.maybe_check(tell)
    assert f"b: {model_health.NO_CREDIT}" in told[1]


def test_a_message_that_did_not_arrive_is_sent_again(world):
    model_health.maybe_check(lambda _text: False)
    told = []
    model_health.maybe_check(lambda text: told.append(text) or True)
    assert len(told) == 1


@pytest.mark.parametrize("change", [{"enabled": False}, {"check_hours": 0}, {"check_hours": "x"}])
def test_it_can_be_turned_off(world, change):
    world.settings.update(change)
    assert not model_health.maybe_check() and not world.asked


def test_a_freeze_stops_it(world):
    autonomy_guard.freeze("stop")
    assert not model_health.maybe_check() and not world.asked


def test_the_owner_is_told_on_a_channel_that_works(monkeypatch):
    import cron.scheduler as scheduler

    tried = []
    monkeypatch.setattr(scheduler, "_expand_routing_tokens", lambda _p: ["matrix", "telegram", "slack"])
    monkeypatch.setattr(scheduler, "_deliver_result", lambda job, *_a, **_k: (
        tried.append(job["deliver"]) or ("off" if job["deliver"] == "matrix" else None)))
    assert scheduler.tell_owner("x", "text") and tried == ["matrix", "telegram"]
