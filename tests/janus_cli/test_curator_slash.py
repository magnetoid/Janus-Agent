"""`/curator` from a chat: output comes back as text, and nobody can answer a
prompt."""

import contextlib
import io
import sys
import threading

import pytest

import janus_cli.curator as curator_cli


@pytest.fixture(autouse=True)
def no_prompt(monkeypatch):
    def ask(*_args):
        raise AssertionError("a chat command must not wait for keyboard input")

    monkeypatch.setattr("builtins.input", ask)


@pytest.fixture
def idle_skills(monkeypatch):
    """Two skills unused for years; returns the names that get archived."""
    import tools.skill_usage as skill_usage

    old = "2020-01-01T00:00:00+00:00"
    monkeypatch.setattr(
        skill_usage, "agent_created_report",
        lambda: [{"name": n, "created_at": old} for n in ("alpha", "beta")],
    )
    archived = []
    monkeypatch.setattr(
        skill_usage, "archive_skill", lambda n: (archived.append(n) or True, "ok")
    )
    return archived


def test_output_is_returned_not_printed(monkeypatch, capsys):
    import tools.skill_usage as skill_usage

    monkeypatch.setattr(skill_usage, "list_archived_skill_names", lambda: ["gone"])
    assert "gone" in curator_cli.run_slash("list-archived")
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err == ""


def test_no_arguments_means_status(monkeypatch):
    def status(_args):
        curator_cli._echo("the status")

    monkeypatch.setattr(curator_cli, "_cmd_status", status)
    assert curator_cli.run_slash("") == "the status"


def test_a_running_review_cannot_leave_the_streams_replaced(monkeypatch):
    """The review thread redirects the process streams itself and outlives the
    command. If the command did so too, the thread would put the command's
    buffer back as ``sys.stdout`` for good."""
    from agent import curator

    started, finish, threads = threading.Event(), threading.Event(), []

    def review():
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            started.set()
            finish.wait(10)

    def start(**_kwargs):
        threads.append(threading.Thread(target=review))
        threads[0].start()
        started.wait(10)
        return {}

    monkeypatch.setattr(curator, "is_enabled", lambda: True)
    monkeypatch.setattr(curator, "run_curator_review", start)
    before = sys.stdout, sys.stderr
    try:
        assert "background" in curator_cli.run_slash("run")
    finally:
        finish.set()
        threads[0].join()
        after = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = before
    assert after == before


def test_help_is_returned_not_printed(capsys):
    assert "rollback" in curator_cli.run_slash("--help")
    assert "--days" in curator_cli.run_slash("prune --help")
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err == ""


def test_prune_without_yes_lists_and_changes_nothing(idle_skills):
    out = curator_cli.run_slash("prune")
    assert "alpha" in out and "beta" in out
    assert "-y" in out
    assert idle_skills == []


def test_prune_with_yes_archives(idle_skills):
    curator_cli.run_slash("prune -y")
    assert sorted(idle_skills) == ["alpha", "beta"]


def test_rollback_without_yes_changes_nothing(monkeypatch, tmp_path):
    from agent import curator_backup

    monkeypatch.setattr(curator_backup, "_resolve_backup", lambda _id: tmp_path / "snap1")
    monkeypatch.setattr(curator_backup, "_read_manifest", lambda _path: {})
    done = []
    monkeypatch.setattr(
        curator_backup, "rollback",
        lambda backup_id: done.append(backup_id) or (True, "restored", None),
    )

    out = curator_cli.run_slash("rollback")
    assert "snap1" in out and "-y" in out
    assert done == []

    assert "restored" in curator_cli.run_slash("rollback -y")
    assert done == ["snap1"]


@pytest.mark.parametrize("text", ["run", "run --sync"])
def test_run_never_waits_for_the_review(monkeypatch, text):
    from agent import curator

    calls = []
    monkeypatch.setattr(curator, "is_enabled", lambda: True)
    monkeypatch.setattr(
        curator, "run_curator_review", lambda **kw: calls.append(kw["synchronous"]) or {}
    )
    assert "background" in curator_cli.run_slash(text)
    assert calls == [False]


@pytest.mark.parametrize("text", ["nonsense", "pin", 'pin "half'])
def test_wrong_usage_is_explained(text):
    assert "usage" in curator_cli.run_slash(text).lower()


def test_an_error_becomes_a_message(monkeypatch):
    def broken(_args):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(curator_cli, "_cmd_status", broken)
    assert "disk on fire" in curator_cli.run_slash("status")


def test_terminal_still_asks(monkeypatch, idle_skills):
    asked = []
    monkeypatch.setattr("builtins.input", lambda q: asked.append(q) or "y")
    assert curator_cli.cli_main(["prune"]) == 0
    assert asked and sorted(idle_skills) == ["alpha", "beta"]
