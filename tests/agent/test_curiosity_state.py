"""Curiosity mode's switch: kept per conversation in the session row."""
import json

import pytest

from agent import curiosity_state as cs
from janus_state import SessionDB


@pytest.fixture
def db(tmp_path):
    d = SessionDB(db_path=tmp_path / "state.db")
    d.create_session("root", "cli")
    return d


def test_default_comes_from_config(db):
    assert cs.is_on(db, "root") is False
    assert cs.is_on(db, "root", {"curiosity": {"enabled": True}}) is True


def test_set_on_persists_and_keeps_other_model_config_keys(db):
    db.create_session("branched", "cli", model_config={"_branched_from": "x"})
    cs.set_on(db, "branched", True)
    assert cs.is_on(db, "branched") is True
    stored = json.loads(db.get_session("branched")["model_config"])
    assert stored["_branched_from"] == "x"


def test_compressed_child_inherits(db):
    db.create_session("child", "cli", parent_session_id="root")
    cs.set_on(db, "root", True)
    assert cs.is_on(db, "child") is True


def test_child_can_turn_it_off(db):
    db.create_session("child", "cli", parent_session_id="root")
    cs.set_on(db, "root", True)
    cs.set_on(db, "child", False)
    assert cs.is_on(db, "child") is False
    assert cs.is_on(db, "root") is True


def test_new_root_session_uses_default(db):
    cs.set_on(db, "root", True)
    db.create_session("fresh", "cli")
    assert cs.is_on(db, "fresh") is False


def test_two_chats_are_independent(db):
    db.create_session("other", "telegram")
    cs.set_on(db, "root", True)
    assert cs.is_on(db, "other") is False


def test_set_on_unknown_session_raises(db):
    with pytest.raises(KeyError):
        cs.set_on(db, "nope", True)


def test_default_config_has_it_off():
    from janus_cli.config import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["curiosity"]["enabled"] is False
    assert DEFAULT_CONFIG["auxiliary"]["curiosity"]["provider"] == "auto"
