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


TAG = "janus-run-%016x"


@pytest.fixture
def recorded(config_file):
    """Save a run as the recorder would."""
    from tools.environments import fence_report

    def save(number, label, gaps=(), **findings):
        tag = TAG % number
        fence_report.begin(tag, label)
        path = fence_report.folder() / f"{tag}.json"
        fence_report._write(path, {**fence_report._read(path), "state": "done", "findings": findings})
        for reason in gaps:
            fence_report.gap(tag, reason)
    return save


def test_report_names_the_folder_and_the_command(recorded, capsys, tmp_path):
    from janus_constants import get_janus_home

    shop = tmp_path / "shop"
    (shop / ".git").mkdir(parents=True)
    (shop / "a b").mkdir()
    secret = str(get_janus_home() / ".env")
    recorded(1, "abc123", write={f"{shop}/a b/x": 2, secret: 1})
    recorded(2, "abc123", write={f"{shop}/y": 3}, read={secret: 4})
    recorded(3, "kanban:t1", write={f"{shop}/z": 1})
    assert cli("report") == 0
    out = capsys.readouterr().out
    books, kanban = out.split("Books (abc123): 2 runs")[1].split("kanban:t1: 1 run")
    assert f"{shop}  (5)" in books
    command = next(line for line in books.splitlines() if "janus sandbox allow" in line)
    assert f"allow abc123 --write-root {shop}" in command and ".env" not in command
    assert f"{secret}  (1)" in books and f"{secret}  (4)" in books
    assert f"- {shop}" in kanban and "sandbox allow" not in kanban


def test_report_shows_a_closed_folder_inside_an_open_one(recorded, config_file, capsys, tmp_path):
    import yaml

    work = tmp_path / "work"
    (work / "private").mkdir(parents=True)
    config = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    section = config.setdefault("terminal", {}).setdefault("sandbox", {})
    section.update(mode="report", write_roots=[str(work)], read_deny=[str(work / "private")])
    config_file.write_text(yaml.safe_dump(config), encoding="utf-8")
    recorded(1, "kanban:t1", write={f"{work}/private/data": 2, f"{work}/open": 1})
    assert cli("report") == 0
    out = capsys.readouterr().out
    assert f"{work}/private/data  (2)" in out.split("no setting opens")[1] and f"{work}/open" not in out


def test_report_command_keeps_what_the_job_has(recorded, answer, capsys, tmp_path):
    assert cli("allow", "abc123", "--write-root", "/w/kept") == 0
    (tmp_path / "shop/.git").mkdir(parents=True)
    recorded(1, "abc123", write={f"{tmp_path}/shop/y": 3, "/w/kept/f": 7, "/w/x/f": 7})
    capsys.readouterr()
    cli("report", "--job", "Books")
    out = capsys.readouterr().out
    assert "--write-root /w/kept" in out and f"--write-root {tmp_path}/shop" in out
    assert "(7)" not in out  # both are open now


def test_report_never_calls_an_unread_run_clean(recorded, capsys):
    recorded(1, "abc123", gaps=["the system log could not be read"])
    recorded(2, "d1")
    cli("report")
    out = capsys.readouterr().out
    assert "1 not fully recorded" in out and "unknown: the system log could not be read" in out
    assert out.count("Nothing would be blocked.") == 1


def test_report_is_open_to_a_run_without_a_person(recorded, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    recorded(1, "d1")
    assert cli("report", "--job", "d1") == 0 and cli("report", "--job", "d2") == 0
    assert "No run was recorded" in capsys.readouterr().out
    assert cli("allow", "d1") == 2


def test_health_tells_the_mode_and_the_reason(monkeypatch):
    from tools.environments import fence

    def config(mode):
        return {"terminal": {"sandbox": {"mode": mode}}}

    monkeypatch.setattr(fence, "check_starts", lambda _policy: None)
    assert [sandbox.health(config(m)) for m in ("off", "report", "enforce")] == [
        ("off", ""), ("report", ""), ("enforce", "")]

    def fail(_policy):
        raise fence.FenceError("rejected")

    monkeypatch.setattr(fence, "check_starts", fail)
    assert sandbox.health(config("enforce")) == ("enforce", "rejected")
    assert sandbox.health(config("off")) == ("off", "")
    assert sandbox.health(config("x"))[0] == "x" and sandbox.health(config("x"))[1]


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
