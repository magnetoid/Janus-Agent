"""A kanban worker is an unattended run, though the CLI marks it interactive."""

import pytest

from tools import approval
from tools.approval import check_execute_code_guard


@pytest.fixture(autouse=True)
def cli_process(monkeypatch):
    for var in ("JANUS_GATEWAY_SESSION", "JANUS_EXEC_ASK", "JANUS_CRON_SESSION", "JANUS_KANBAN_TASK"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("JANUS_INTERACTIVE", "1")
    monkeypatch.setattr(approval, "_YOLO_MODE_FROZEN", False)
    monkeypatch.setattr(approval, "_get_approval_mode", lambda: "manual")


@pytest.mark.parametrize("mode, approved", [("deny", False), ("approve", True)])
def test_worker_follows_headless_mode(monkeypatch, mode, approved):
    monkeypatch.setenv("JANUS_KANBAN_TASK", "t_1")
    monkeypatch.setattr(approval, "_get_headless_approval_mode", lambda: mode)
    assert check_execute_code_guard("print(1)", "local")["approved"] is approved


def test_a_person_at_the_cli_is_not_affected(monkeypatch):
    monkeypatch.setattr(approval, "_get_headless_approval_mode", lambda: "deny")
    assert check_execute_code_guard("print(1)", "local")["approved"] is True


def test_worker_in_a_container_is_still_skipped(monkeypatch):
    monkeypatch.setenv("JANUS_KANBAN_TASK", "t_1")
    monkeypatch.setattr(approval, "_get_headless_approval_mode", lambda: "deny")
    assert check_execute_code_guard("print(1)", "docker")["approved"] is True
