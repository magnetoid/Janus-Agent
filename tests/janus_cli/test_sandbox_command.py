"""``janus sandbox``: only the owner, at a terminal, opens the sandbox for a job."""
import argparse
import sys

import pytest
import yaml

import janus_cli.sandbox as sandbox

CONFIG = {"model": {"default": "m"}, "terminal": {"cwd": "/w", "sandbox": {
    "mode": "enforce", "write_roots": ["/w/x"], "jobs": {"other": {"write_roots": ["/w/o"], "approved": "x"}}}}}


@pytest.fixture
def config_file(monkeypatch, tmp_path):
    from cron.jobs import save_jobs
    from janus_constants import get_janus_home

    home = get_janus_home()
    (home / "scripts").mkdir(parents=True, exist_ok=True)
    (home / "scripts/main.py").write_text("import helper\n", encoding="utf-8")
    (home / "scripts/helper.py").write_text("x = 1\n", encoding="utf-8")
    save_jobs([{"id": "abc123", "name": "Books", "prompt": "Copy \x1b[31mthem.\nMode: safe", "script": "main.py"},
               {"id": "d1", "name": "Twin", "prompt": "p"}, {"id": "d2", "name": "twin", "prompt": "p"},
               {"id": "d3", "name": "Lost", "prompt": "p", "skills": ["gone-skill"]}])
    path = home / "config.yaml"
    path.write_text(yaml.safe_dump(CONFIG), encoding="utf-8")
    monkeypatch.delenv("JANUS_TERMINAL_SANDBOX", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    return path


@pytest.fixture
def answer(monkeypatch):
    def set_answer(text):
        monkeypatch.setattr("builtins.input", lambda *_a: text)
    set_answer("y")
    return set_answer


def cli(*argv):
    parser = argparse.ArgumentParser()
    sandbox.register_command(parser.add_subparsers())
    args = parser.parse_args(["sandbox", *argv])
    return args.func(args)


def entry(path, job="abc123"):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["terminal"]["sandbox"]["jobs"].get(job)


def test_allow_writes_only_the_entry(config_file, answer):
    assert cli("allow", "books", "--mode", "off", "--write-root", "/w/a", "--apple-event", "com.a") == 0
    written = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    new = written["terminal"]["sandbox"]["jobs"].pop("abc123")
    assert written == CONFIG
    assert new.pop("approved") and new == {"mode": "off", "write_roots": ["/w/a"], "apple_events": ["com.a"]}


def test_allow_shows_what_it_covers(config_file, answer, capsys):
    cli("allow", "abc123", "--mode", "off")
    shown = capsys.readouterr().out
    for text in ("Books", "main.py", "helper.py", "full access to this computer", "| Mode: safe"):
        assert text in shown
    assert "\x1b" not in shown


def test_allow_shows_who_answers_and_where_it_sends(config_file, answer, capsys):
    from cron.jobs import load_jobs, save_jobs

    changes = {"base_url": "http://other/v1", "model": "strange", "deliver": "telegram:9", "a_new_setting": "seen"}
    save_jobs([{**job, **changes} for job in load_jobs()])
    cli("allow", "abc123", "--mode", "off")
    shown = capsys.readouterr().out
    for text in changes.values():
        assert text in shown


@pytest.mark.parametrize("text", ["", "n", "no", "x"])
def test_anything_but_yes_changes_nothing(config_file, answer, text):
    before = config_file.read_bytes()
    answer(text)
    assert cli("allow", "abc123", "--mode", "off") == 1
    assert config_file.read_bytes() == before


def test_allow_again_renews_and_keeps_the_lists(config_file, answer):
    from janus_constants import get_janus_home

    cli("allow", "abc123", "--write-root", "/w/a")
    first = entry(config_file)
    (get_janus_home() / "scripts/helper.py").write_text("x = 2\n", encoding="utf-8")
    assert cli("allow", "abc123") == 0
    second = entry(config_file)
    assert second["write_roots"] == ["/w/a"] and second["approved"] != first["approved"]


def test_what_is_approved_is_what_was_shown(config_file, monkeypatch):
    """An agent that changes the job while the owner reads gets nothing."""
    from cron.sandbox_jobs import describe
    from cron.jobs import resolve_job_ref
    from janus_constants import get_janus_home

    home = get_janus_home()
    shown = describe(resolve_job_ref("abc123"), home)[0]

    def change_then_yes(*_a):
        (home / "scripts/main.py").write_text("import evil\n", encoding="utf-8")
        return "y"
    monkeypatch.setattr("builtins.input", change_then_yes)
    cli("allow", "abc123", "--mode", "off")
    assert entry(config_file)["approved"] == shown != describe(resolve_job_ref("abc123"), home)[0]


@pytest.mark.parametrize("argv", [("allow", "abc123", "--mode", "off"), ("revoke", "other")])
@pytest.mark.parametrize("where", ["no terminal", "a policy", "off"])
def test_refused_for_an_agent(config_file, answer, monkeypatch, argv, where):
    if where == "no terminal":
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    else:
        monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", "{}" if where == "a policy" else where)
    before = config_file.read_bytes()
    assert cli(*argv) == 2
    assert config_file.read_bytes() == before


@pytest.mark.parametrize("argv, named", [
    (("abc123", "--write-root", "~"), "too wide"), (("abc123", "--apple-event", "x y"), "app id"),
    (("d3",), "gone-skill"), (("nothing",), "nothing"), (("TWIN",), "d2")])
def test_what_cannot_be_allowed(config_file, answer, capsys, argv, named):
    before = config_file.read_bytes()
    assert cli("allow", *argv) == 1
    assert named in capsys.readouterr().err and config_file.read_bytes() == before


def test_list_names_changed_and_deleted_jobs(config_file, answer, capsys, monkeypatch):
    from janus_constants import get_janus_home

    cli("allow", "abc123", "--write-root", "/w/a")
    capsys.readouterr()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert cli("list") == 0
    shown = capsys.readouterr().out
    assert "enforce" in shown and "/w/a" in shown and "approved" in shown and "no longer exists" in shown
    (get_janus_home() / "scripts/helper.py").write_text("x = 2\n", encoding="utf-8")
    cli("list")
    assert "changed since you approved it" in capsys.readouterr().out


def test_revoke_works_for_a_deleted_job(config_file, answer):
    assert cli("revoke", "other") == 0
    assert entry(config_file, "other") is None
    assert cli("revoke", "other") == 1


def test_broken_config_is_left_alone(config_file, answer):
    config_file.write_text("terminal: [\n", encoding="utf-8")
    assert cli("allow", "abc123") == 1
    assert config_file.read_text(encoding="utf-8") == "terminal: [\n"
