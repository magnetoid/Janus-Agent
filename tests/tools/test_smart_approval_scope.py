"""A smart approval covers the one command the reviewer looked at.

The reviewer judges a specific command ("rm -rf build is fine"). That
verdict says nothing about the next command that happens to match the
same pattern, so it must not be stored as a session-wide approval.
"""

import pytest

import tools.approval as approval


@pytest.fixture
def smart_cli(monkeypatch):
    """Interactive CLI session in smart mode with a scripted reviewer."""
    monkeypatch.setenv("JANUS_INTERACTIVE", "1")
    monkeypatch.delenv("JANUS_EXEC_ASK", raising=False)
    monkeypatch.setattr(approval, "_get_approval_mode", lambda: "smart")
    monkeypatch.setattr(approval, "_YOLO_MODE_FROZEN", False)
    monkeypatch.setattr(approval, "_is_cron_session", lambda: False)
    monkeypatch.setattr(approval, "_is_gateway_approval_context", lambda: False)
    monkeypatch.setattr(
        "tools.tirith_security.check_command_security",
        lambda command: {"action": "allow", "findings": [], "summary": ""},
    )
    token = approval.set_current_session_key("smart-scope")
    approval.clear_session("smart-scope")
    reviewed = []
    verdicts = {}

    def reviewer(command, description):
        reviewed.append(command)
        return verdicts.get(command, "deny")

    monkeypatch.setattr(approval, "_smart_approve", reviewer)
    yield reviewed, verdicts
    approval.clear_session("smart-scope")
    approval.reset_current_session_key(token)


def test_second_command_of_the_same_pattern_is_reviewed_again(smart_cli):
    reviewed, verdicts = smart_cli
    verdicts["rm -rf build"] = "approve"

    first = approval.check_all_command_guards("rm -rf build", "local")
    second = approval.check_all_command_guards("rm -rf ~/Documents", "local")

    assert first["approved"] is True
    assert reviewed == ["rm -rf build", "rm -rf ~/Documents"]
    assert second["approved"] is False
    assert second.get("smart_denied") is True


def test_smart_approval_does_not_become_a_session_approval(smart_cli):
    _reviewed, verdicts = smart_cli
    verdicts["rm -rf build"] = "approve"

    approval.check_all_command_guards("rm -rf build", "local")

    _dangerous, pattern_key, _desc = approval.detect_dangerous_command("rm -rf build")
    assert approval.is_approved("smart-scope", pattern_key) is False


def test_a_users_session_approval_still_skips_the_reviewer(smart_cli):
    reviewed, _verdicts = smart_cli
    _dangerous, pattern_key, _desc = approval.detect_dangerous_command("rm -rf build")
    approval.approve_session("smart-scope", pattern_key)

    result = approval.check_all_command_guards("rm -rf other", "local")

    assert result["approved"] is True
    assert reviewed == []
