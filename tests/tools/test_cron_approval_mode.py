"""Tests for approvals.cron_mode — configurable approval behavior for cron jobs."""

import pytest

import tools.approval as approval_module
from tools.approval import (
    _get_cron_approval_mode,
    check_all_command_guards,
    check_dangerous_command,
    detect_dangerous_command,
)


@pytest.fixture(autouse=True)
def _clear_approval_state():
    approval_module._permanent_approved.clear()
    approval_module.clear_session("default")
    approval_module.clear_session("test-session")
    yield
    approval_module._permanent_approved.clear()
    approval_module.clear_session("default")
    approval_module.clear_session("test-session")


# ---------------------------------------------------------------------------
# _get_cron_approval_mode() config parsing
# ---------------------------------------------------------------------------

class TestCronApprovalModeParsing:
    def test_default_is_deny(self):
        """When no config is set, cron_mode defaults to 'deny'."""
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {}}):
            assert _get_cron_approval_mode() == "deny"

    def test_explicit_deny(self):
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": "deny"}}):
            assert _get_cron_approval_mode() == "deny"

    def test_explicit_approve(self):
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": "approve"}}):
            assert _get_cron_approval_mode() == "approve"

    def test_off_maps_to_approve(self):
        """'off' is an alias for 'approve' (matches --yolo semantics)."""
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": "off"}}):
            assert _get_cron_approval_mode() == "approve"

    def test_allow_maps_to_approve(self):
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": "allow"}}):
            assert _get_cron_approval_mode() == "approve"

    def test_yes_maps_to_approve(self):
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": "yes"}}):
            assert _get_cron_approval_mode() == "approve"

    def test_case_insensitive(self):
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": "APPROVE"}}):
            assert _get_cron_approval_mode() == "approve"

    def test_unknown_value_defaults_to_deny(self):
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": "maybe"}}):
            assert _get_cron_approval_mode() == "deny"

    def test_config_load_failure_defaults_to_deny(self):
        """If config loading fails entirely, default to deny (safe)."""
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", side_effect=RuntimeError("config broken")):
            assert _get_cron_approval_mode() == "deny"

    def test_yaml_boolean_false_maps_to_deny(self):
        """YAML 1.1 parses bare 'off' as False. Ensure it maps to deny."""
        from unittest.mock import patch as mock_patch
        with mock_patch("janus_cli.config.load_config", return_value={"approvals": {"cron_mode": False}}):
            # str(False) = "False", which is not in the approve set, so deny
            assert _get_cron_approval_mode() == "deny"


# ---------------------------------------------------------------------------
# check_dangerous_command() with cron session
# ---------------------------------------------------------------------------

class TestCronDenyMode:
    """When JANUS_CRON_SESSION is set and cron_mode=deny, dangerous commands are blocked."""

    def test_dangerous_command_blocked_in_cron_deny_mode(self, monkeypatch):
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = check_dangerous_command("rm -rf /tmp/stuff", "local")
            assert not result["approved"]
            assert "BLOCKED" in result["message"]
            assert "cron_mode" in result["message"]

    def test_safe_command_allowed_in_cron_deny_mode(self, monkeypatch):
        """Non-dangerous commands still work even with cron_mode=deny."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = check_dangerous_command("ls -la", "local")
            assert result["approved"]

    def test_multiple_dangerous_patterns_blocked(self, monkeypatch):
        """All dangerous patterns are blocked, not just rm."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        dangerous_commands = [
            "rm -rf /",
            "chmod 777 /etc/passwd",
            "mkfs.ext4 /dev/sda1",
            "dd if=/dev/zero of=/dev/sda",
        ]

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            for cmd in dangerous_commands:
                is_dangerous, _, _ = detect_dangerous_command(cmd)
                if is_dangerous:
                    result = check_dangerous_command(cmd, "local")
                    assert not result["approved"], f"Should be blocked: {cmd}"
                    assert "BLOCKED" in result["message"]

    def test_block_message_includes_description(self, monkeypatch):
        """The block message should mention what pattern was matched."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = check_dangerous_command("rm -rf /tmp/stuff", "local")
            assert not result["approved"]
            # Should contain the description of what was flagged
            assert "dangerous" in result["message"].lower() or "delete" in result["message"].lower()


class TestCronApproveMode:
    """When JANUS_CRON_SESSION is set and cron_mode=approve, dangerous commands pass through."""

    def test_dangerous_command_allowed_in_cron_approve_mode(self, monkeypatch):
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="approve"):
            result = check_dangerous_command("rm -rf /tmp/stuff", "local")
            assert result["approved"]


# ---------------------------------------------------------------------------
# check_all_command_guards() with cron session
# ---------------------------------------------------------------------------

class TestCronDenyModeAllGuards:
    """The combined guard function also respects cron_mode."""

    def test_dangerous_command_blocked_in_combined_guard(self, monkeypatch):
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_EXEC_ASK", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = check_all_command_guards("rm -rf /tmp/stuff", "local")
            assert not result["approved"]
            assert "BLOCKED" in result["message"]

    def test_safe_command_allowed_in_combined_guard(self, monkeypatch):
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_EXEC_ASK", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = check_all_command_guards("echo hello", "local")
            assert result["approved"]

    def test_combined_guard_approve_mode(self, monkeypatch):
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_EXEC_ASK", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="approve"):
            result = check_all_command_guards("rm -rf /tmp/stuff", "local")
            assert result["approved"]


# ---------------------------------------------------------------------------
# Edge cases: cron mode interaction with other approval mechanisms
# ---------------------------------------------------------------------------

class TestCronModeInteractions:
    """Cron mode should NOT interfere with other approval bypass mechanisms."""

    def test_container_env_still_auto_approves(self, monkeypatch):
        """Docker/sandbox environments bypass approvals regardless of cron_mode."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        from unittest.mock import patch as mock_patch
        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = check_dangerous_command("rm -rf /", "docker")
            assert result["approved"]

    def test_yolo_overrides_cron_deny(self, monkeypatch):
        """--yolo still bypasses cron_mode=deny for dangerous (non-hardline) commands."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.setenv("JANUS_YOLO_MODE", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)

        # _YOLO_MODE_FROZEN is frozen at module import time (security: prevents
        # prompt injection from runtime-setting JANUS_YOLO_MODE). When the
        # test process imports tools.approval BEFORE this test sets the env,
        # the frozen value is False and yolo-bypass paths don't activate.
        # Patch the module attribute directly to simulate process-startup
        # with JANUS_YOLO_MODE=1.
        from unittest.mock import patch as mock_patch
        import tools.approval
        with (
            mock_patch.object(tools.approval, "_YOLO_MODE_FROZEN", True),
            mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"),
        ):
            # Use a dangerous-but-not-hardline command — `rm -rf /` is now
            # hardline-blocked regardless of yolo (see test_hardline_blocklist.py).
            result = check_dangerous_command("rm -rf /tmp/stuff", "local")
            assert result["approved"]

    @pytest.mark.parametrize("headless_mode, approved", [("approve", True), ("deny", False)])
    def test_non_cron_headless_is_governed_by_headless_mode(
        self, monkeypatch, headless_mode, approved
    ):
        """Without JANUS_CRON_SESSION, cron_mode must not decide anything.

        A non-cron, non-interactive, non-gateway session (scripted usage) is a
        *headless* session, governed by approvals.headless_mode. cron_mode is
        pinned to the opposite verdict in each case, so a regression that
        consults cron_mode outside cron sessions flips the result and fails.
        """
        monkeypatch.delenv("JANUS_CRON_SESSION", raising=False)
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)

        opposite_cron_mode = "deny" if approved else "approve"

        from unittest.mock import patch as mock_patch
        with (
            mock_patch("tools.approval._get_cron_approval_mode",
                       return_value=opposite_cron_mode),
            mock_patch("tools.approval._get_headless_approval_mode",
                       return_value=headless_mode),
        ):
            result = check_dangerous_command("rm -rf /tmp/stuff", "local")

        assert result["approved"] is approved
        if not approved:
            # The block must be attributed to the headless policy, not cron's.
            assert "headless_mode" in result["message"]
            assert "cron_mode" not in result["message"]


class TestCronWithGatewayOrigin:
    """Cron jobs originating from a gateway platform must NOT be treated as gateway.

    cron/scheduler.py binds JANUS_SESSION_PLATFORM via contextvars for
    delivery routing (so cron output lands back in the origin chat). The
    API-server approvals work (PR #20311) made check_dangerous_command treat
    any contextvar-bound platform as a gateway session. That would route
    cron-from-telegram/discord/etc. through submit_pending with no listener,
    hanging the job instead of respecting approvals.cron_mode.
    """

    def test_cron_with_telegram_origin_uses_cron_mode_not_gateway(self, monkeypatch):
        """Cron + contextvar platform=telegram + cron_mode=deny → BLOCKED, not pending."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)
        monkeypatch.delenv("JANUS_EXEC_ASK", raising=False)

        from gateway.session_context import set_session_vars, clear_session_vars
        tokens = set_session_vars(platform="telegram", chat_id="123")
        try:
            from unittest.mock import patch as mock_patch
            with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
                result = check_dangerous_command("rm -rf /tmp/stuff", "local")
                # Cron-mode path: BLOCKED message, NOT pending/approval_required.
                assert not result["approved"]
                assert "BLOCKED" in result["message"]
                assert "cron_mode" in result["message"]
                assert result.get("status") != "approval_required"
        finally:
            clear_session_vars(tokens)

    def test_cron_with_telegram_origin_approve_mode_allows(self, monkeypatch):
        """Cron + contextvar platform=telegram + cron_mode=approve → allowed via cron path."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)
        monkeypatch.delenv("JANUS_EXEC_ASK", raising=False)

        from gateway.session_context import set_session_vars, clear_session_vars
        tokens = set_session_vars(platform="discord", chat_id="456")
        try:
            from unittest.mock import patch as mock_patch
            with mock_patch("tools.approval._get_cron_approval_mode", return_value="approve"):
                result = check_dangerous_command("rm -rf /tmp/stuff", "local")
                assert result["approved"]
                # Should NOT be a gateway-approval response.
                assert result.get("status") != "approval_required"
        finally:
            clear_session_vars(tokens)

    def test_cron_with_telegram_origin_combined_guard_uses_cron_mode(self, monkeypatch):
        """check_all_command_guards must also honor cron_mode over gateway classification."""
        monkeypatch.setenv("JANUS_CRON_SESSION", "1")
        monkeypatch.delenv("JANUS_INTERACTIVE", raising=False)
        monkeypatch.delenv("JANUS_GATEWAY_SESSION", raising=False)
        monkeypatch.delenv("JANUS_YOLO_MODE", raising=False)
        monkeypatch.delenv("JANUS_EXEC_ASK", raising=False)

        from gateway.session_context import set_session_vars, clear_session_vars
        tokens = set_session_vars(platform="telegram", chat_id="789")
        try:
            from unittest.mock import patch as mock_patch
            with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
                result = check_all_command_guards("rm -rf /tmp/stuff", "local")
                assert not result["approved"]
                assert "BLOCKED" in result["message"]
                assert result.get("status") != "approval_required"
        finally:
            clear_session_vars(tokens)


# ---------------------------------------------------------------------------
# Cron jobs hosted by the gateway or the desktop backend
# ---------------------------------------------------------------------------

# The process-wide flags each host sets for its own live sessions.
_HOST_SURFACES = {
    "gateway": {"JANUS_EXEC_ASK": "1"},
    "desktop": {"JANUS_INTERACTIVE": "1"},
}


@pytest.fixture()
def cron_job_in_host(monkeypatch, request):
    """A cron job running inside a gateway or desktop process.

    The scheduler marks the job with a contextvar (gateway.session_context),
    not os.environ, so the host's own process-wide flags stay set around it.
    """
    from gateway.session_context import _VAR_MAP

    for name in ("JANUS_CRON_SESSION", "JANUS_GATEWAY_SESSION", "JANUS_YOLO_MODE",
                 "JANUS_EXEC_ASK", "JANUS_INTERACTIVE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in _HOST_SURFACES[request.param].items():
        monkeypatch.setenv(name, value)

    def _no_human(*_a, **_kw):
        raise AssertionError("a cron job asked a human to approve a command")

    monkeypatch.setattr(approval_module, "prompt_dangerous_approval", _no_human)
    token = _VAR_MAP["JANUS_CRON_SESSION"].set("1")
    yield request.param
    _VAR_MAP["JANUS_CRON_SESSION"].reset(token)


_GUARDS = {
    "check_dangerous_command": lambda cmd: check_dangerous_command(cmd, "local"),
    "check_all_command_guards": lambda cmd: check_all_command_guards(cmd, "local"),
}


@pytest.mark.parametrize("cron_job_in_host", sorted(_HOST_SURFACES), indirect=True)
@pytest.mark.parametrize("guard", sorted(_GUARDS))
class TestCronModeInsideTheHostProcess:
    """approvals.cron_mode decides for a cron job wherever the scheduler runs.

    Nobody answers an approval for a cron job: in the gateway the request
    has no listener and the command ends up pending, and in the desktop
    backend it goes to a prompt meant for the chat on screen.
    """

    def test_deny_blocks_the_command(self, cron_job_in_host, guard):
        from unittest.mock import patch as mock_patch

        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = _GUARDS[guard]("rm -rf /tmp/stuff")

        assert not result["approved"]
        assert "BLOCKED" in result["message"]
        assert "cron_mode" in result["message"]
        assert result.get("status") != "approval_required"

    def test_approve_runs_the_command(self, cron_job_in_host, guard):
        from unittest.mock import patch as mock_patch

        with mock_patch("tools.approval._get_cron_approval_mode", return_value="approve"):
            result = _GUARDS[guard]("rm -rf /tmp/stuff")

        assert result["approved"]
        assert result.get("status") != "approval_required"

    def test_safe_command_runs_under_deny(self, cron_job_in_host, guard):
        from unittest.mock import patch as mock_patch

        with mock_patch("tools.approval._get_cron_approval_mode", return_value="deny"):
            result = _GUARDS[guard]("ls -la /tmp")

        assert result["approved"]


@pytest.mark.parametrize("cron_job_in_host", sorted(_HOST_SURFACES), indirect=True)
def test_credential_fill_is_blocked_for_a_cron_job_in_the_host(cron_job_in_host):
    """No one is there to approve typing a saved password into a page."""
    from tools.approval import check_credential_fill_guard

    result = check_credential_fill_guard("example.com")

    assert result["approved"] is False
    assert result["outcome"] == "blocked"
    assert "nobody is present" in result["message"]
