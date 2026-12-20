"""/curiosity on|off|status, shared by the CLI and the gateway."""
import pytest

from agent import curiosity_log, curiosity_state as cs
from agent.curiosity_state import command_reply
from janus_state import SessionDB


@pytest.fixture
def db(tmp_path):
    d = SessionDB(db_path=tmp_path / "state.db")
    d.create_session("s1", "cli")
    return d


def test_on_then_status(db):
    assert command_reply(db, "s1", "on") == "Curiosity mode is on for this conversation."
    assert cs.is_on(db, "s1") is True
    assert command_reply(db, "s1", "status").startswith("Curiosity mode: on.")


def test_off(db):
    command_reply(db, "s1", "on")
    assert command_reply(db, "s1", "off") == "Curiosity mode is off for this conversation."
    assert cs.is_on(db, "s1") is False


def test_no_argument_is_status(db):
    assert command_reply(db, "s1", "").startswith("Curiosity mode: off.")


def test_bad_argument_gives_usage(db):
    assert command_reply(db, "s1", "maybe") == "Usage: /curiosity [on|off|status]"


def test_no_session_yet(db):
    assert command_reply(db, "missing", "on") == "Send a message first, then switch curiosity mode on."
    assert command_reply(db, None, "on") == "Send a message first, then switch curiosity mode on."


def test_status_counts_come_from_the_log(db):
    curiosity_log.append({"session_id": "s1", "look_id": "a", "kept": 2, "web_calls": 0})
    curiosity_log.append({"session_id": "s1", "look_id": "b", "kept": 0})
    curiosity_log.append({"session_id": "s2", "look_id": "c", "kept": 1})
    curiosity_log.append({"look_id": "a", "check": "pass"})  # outcome line, not a look
    curiosity_log.append({"session_id": "s1", "outcome": "skipped_simple"})  # no look ran
    assert curiosity_log.session_counts("s1") == {"looks": 2, "notes": 1, "web_calls": 0}
    assert command_reply(db, "s1", "status") == "Curiosity mode: off. This conversation: 2 looks, 1 notes added."


def test_log_lives_under_janus_home():
    from janus_constants import get_janus_home

    assert curiosity_log.log_path() == get_janus_home() / "learning" / "curiosity.jsonl"


def test_command_is_registered():
    from janus_cli.commands import resolve_command

    cmd = resolve_command("curiosity")
    assert cmd is not None and cmd.name == "curiosity"
