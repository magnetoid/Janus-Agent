"""approvals.headless_mode must govern the guard the terminal tool really calls.

The terminal goes through ``check_all_command_guards``. It used to approve
everything outside CLI / gateway / ask sessions, so ``headless_mode: deny``
(the default) only applied to a function no production code calls.
"""

from unittest.mock import patch

import pytest

from tools import approval
from tools.approval import check_all_command_guards


@pytest.fixture()
def headless(monkeypatch):
    for var in ("JANUS_INTERACTIVE", "JANUS_GATEWAY_SESSION", "JANUS_EXEC_ASK",
                "JANUS_YOLO_MODE", "JANUS_CRON_SESSION"):
        monkeypatch.delenv(var, raising=False)
    with (
        patch.object(approval, "_YOLO_MODE_FROZEN", False),
        patch.object(approval, "_get_approval_mode", return_value="manual"),
        patch.object(approval, "_is_cron_session", return_value=False),
        patch.object(approval, "_is_gateway_approval_context", return_value=False),
        # The opposite verdict, so consulting cron_mode here flips the result.
        patch.object(approval, "_get_cron_approval_mode", return_value="approve"),
    ):
        yield


def test_deny_blocks_a_dangerous_command(headless):
    with patch.object(approval, "_get_headless_approval_mode", return_value="deny"):
        result = check_all_command_guards("rm -rf /tmp/stuff", "local")
    assert result["approved"] is False
    assert "headless_mode" in result["message"]


def test_deny_lets_a_harmless_command_through(headless):
    with patch.object(approval, "_get_headless_approval_mode", return_value="deny"):
        assert check_all_command_guards("ls -la", "local")["approved"] is True


def test_approve_keeps_the_old_behaviour(headless):
    with patch.object(approval, "_get_headless_approval_mode", return_value="approve"):
        assert check_all_command_guards("rm -rf /tmp/stuff", "local")["approved"] is True


def test_require_gateway_does_not_auto_approve(headless):
    with patch.object(approval, "_get_headless_approval_mode", return_value="require_gateway"):
        result = check_all_command_guards("rm -rf /tmp/stuff", "local")
    assert result["approved"] is False


def test_a_container_is_still_skipped(headless):
    with patch.object(approval, "_get_headless_approval_mode", return_value="deny"):
        assert check_all_command_guards("rm -rf /tmp/stuff", "docker")["approved"] is True


def test_require_gateway_is_not_settled_by_smart_approval(headless):
    """The operator decides; the auxiliary model must not approve in their place."""
    with (
        patch.object(approval, "_get_headless_approval_mode", return_value="require_gateway"),
        patch.object(approval, "_get_approval_mode", return_value="smart"),
        patch.object(approval, "_smart_approve", return_value="approve"),
    ):
        result = check_all_command_guards("rm -rf /tmp/stuff", "local")
    assert result["approved"] is False
    assert not result.get("smart_approved")
