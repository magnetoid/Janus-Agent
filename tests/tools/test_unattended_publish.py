"""approvals.unattended_publish: nothing reaches main from an unwatched run."""
import pytest

import tools.approval as A
from tools.publish_guard import publish_reason


@pytest.mark.parametrize("command", [
    "git push origin main",
    "git push origin MASTER",
    "git push -u origin main",
    "git push origin HEAD:main",
    "git push origin +feature:refs/heads/main",
    "git push origin :main",
    "git push origin feature main",
    "git push",
    "git push origin",
    "git push origin HEAD",
    "git push origin $BRANCH",
    'git push origin "$(git branch --show-current)"',
    "git push --all origin",
    "git push --tags",
    "git push origin refs/tags/v1",
    "git push --repo=origin main",
    "git -C /x/repo -c a=b push origin main",
    "GIT_SSH=x /usr/bin/git push origin main",
    "cd repo && git add . && git commit -m 'x' && git push origin main",
    "git add .\ngit push origin main",
    "git push \\\n  origin main",
    "sudo -E git push origin main",
    "timeout 60 git push origin main",
    "env -u FOO git push origin main",
    "sudo -u root git push origin main",
    "sudo --user=root -g wheel git push origin main",
    "timeout -s KILL 1.5m git push origin main",
    "nice -n 5 git push origin main",
    "echo main | xargs -I {} git push origin main",
    "env -S 'git push origin main'",
    'echo "a (b) $(echo $(git push origin main))"',
    'echo "it\'s $(git push origin main)"',
    "echo 'x' $(git push origin main)",
    "if true; then git push origin main; fi",
    "bash -lc 'git push origin main'",
    "eval 'git push origin main'",
    "echo $(git push origin main)",
    'echo "$(git push origin main)"',
    "echo `git push origin main`",
    "git push origin 'main",
    "gh pr merge 12 --squash",
    "gh -R o/r pr merge 12",
    "gh release create v1",
    "gh api -X PUT repos/o/r/pulls/3/merge",
    "npm publish --access public",
    "uv publish",
    "python3 -m twine upload dist/*",
    "cargo publish",
    "docker push me/app",
])
def test_publishing_commands_are_found(command):
    assert publish_reason(command)


@pytest.mark.parametrize("command", [
    "",
    "git status",
    "git pull origin main",
    "git push origin feature/main-menu",
    "git push -u origin fix/x",
    "git push origin HEAD:fix/x",
    "git push origin main:review/main-copy",
    "git push -o ci.skip origin fix/x",
    "git push --dry-run origin main",
    "git commit -m 'git push origin main'",
    "git commit -m 'one\ntwo'",
    "echo git push origin main",
    "echo '$(git push origin main)'",
    "echo '`git push origin main`'",
    'echo "\\$(git push origin main)"',
    "grep -rn '$(git push origin main)' docs",
    "time echo git push origin main",
    "grep -rn 'npm publish' docs",
    "npm run publish",
    "npm publish --dry-run",
    "gh pr create --title x",
    "gh pr view 12",
    "gh release list",
    "docker build .",
])
def test_ordinary_commands_are_not(command):
    assert publish_reason(command) is None


@pytest.fixture
def config(monkeypatch):
    for var in ("JANUS_INTERACTIVE", "JANUS_EXEC_ASK", "JANUS_GATEWAY_SESSION",
                "JANUS_KANBAN_TASK", "JANUS_CRON_SESSION", "JANUS_SESSION_PLATFORM"):
        monkeypatch.delenv(var, raising=False)
    cfg = {"approvals": {"unattended_publish": "deny", "cron_mode": "approve", "mode": "manual"}}
    monkeypatch.setattr("janus_cli.config.load_config", lambda *a, **k: cfg)
    return cfg["approvals"]


GUARDS = [A.check_all_command_guards, A.check_dangerous_command]


@pytest.mark.parametrize("guard", GUARDS)
@pytest.mark.parametrize("env_type", ["local", "docker"])
@pytest.mark.parametrize("setup", ["cron", "headless", "kanban", "yolo"])
def test_unwatched_runs_are_refused(config, monkeypatch, guard, env_type, setup):
    if setup == "cron":
        # A cron job inside the gateway process, whose flags are its own chats'.
        monkeypatch.setattr(A, "_is_cron_session", lambda: True)
        monkeypatch.setenv("JANUS_EXEC_ASK", "1")
    elif setup == "kanban":
        monkeypatch.setenv("JANUS_KANBAN_TASK", "t1")
        monkeypatch.setenv("JANUS_INTERACTIVE", "1")
    elif setup == "yolo":
        monkeypatch.setattr(A, "_YOLO_MODE_FROZEN", True)
    result = guard("git push origin main", env_type)
    assert result["approved"] is False
    assert "unattended_publish" in result["message"]


@pytest.mark.parametrize("guard", GUARDS)
def test_other_branches_still_go_through(config, monkeypatch, guard):
    monkeypatch.setattr(A, "_is_cron_session", lambda: True)
    assert guard("git push origin fix/x", "local")["approved"] is True


@pytest.mark.parametrize("var", ["JANUS_INTERACTIVE", "JANUS_EXEC_ASK", "JANUS_GATEWAY_SESSION"])
def test_a_watched_session_is_left_alone(config, monkeypatch, var):
    monkeypatch.setenv(var, "1")
    assert A._unattended_publish_block("git push origin main") is None


def test_a_scripted_query_is_unwatched_despite_the_interactive_flag(config, monkeypatch):
    monkeypatch.setenv("JANUS_INTERACTIVE", "1")
    monkeypatch.setattr(A, "_unattended_query", False)
    assert A._unattended_publish_block("git push origin main") is None
    A.mark_unattended_query()
    assert A._unattended_publish_block("git push origin main")["approved"] is False


@pytest.mark.parametrize("quiet,tty,unwatched", [
    (True, True, True), (True, False, True), (False, False, True), (False, True, False),
])
def test_cli_main_marks_scripted_queries(monkeypatch, quiet, tty, unwatched):
    from unittest.mock import MagicMock

    import cli

    class Reached(Exception):
        pass

    def _stop(*a):
        raise Reached

    monkeypatch.setattr(A, "_unattended_query", False)
    monkeypatch.setenv("JANUS_INTERACTIVE", "")
    monkeypatch.setattr(cli, "JanusCLI", MagicMock())
    monkeypatch.setattr(cli, "_collect_query_images", _stop)
    monkeypatch.setattr("signal.signal", lambda *a: None)
    monkeypatch.setattr("sys.stdin", MagicMock(isatty=lambda: tty))
    with pytest.raises(Reached):
        cli.main(query="hi", quiet=quiet)
    assert A._unattended_query is unwatched


def test_allow_is_the_default(config, monkeypatch):
    from janus_cli.config import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["approvals"]["unattended_publish"] == "allow"
    config["unattended_publish"] = "allow"
    monkeypatch.setattr(A, "_is_cron_session", lambda: True)
    assert A.check_all_command_guards("git push origin main", "local")["approved"] is True
