"""Cron jobs that could run from a script: which are suggested, the draft, its trial, and the switch."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

SCRIPT = '"""Check the disk."""\nprint("Disk: OK")\n'


@pytest.fixture
def cron(tmp_path, monkeypatch):
    """Real job, run and script stores in a Janus home of its own."""
    home = tmp_path / ".janus"
    (home / "scripts").mkdir(parents=True)
    monkeypatch.setenv("JANUS_HOME", str(home))
    import cron.jobs as jobs
    from cron import to_script
    from janus_state import SessionDB

    with jobs.use_cron_home(home):
        db = SessionDB(home / "state.db")
        yield SimpleNamespace(home=home, jobs=jobs, to_script=to_script, db=db)
        db.close()


def _job(cron, **kw):
    kw.setdefault("prompt", "Check the disk. Reply: Disk: OK or Disk: ISSUE.")
    kw.setdefault("schedule", "every 1h")
    kw.setdefault("name", "Disk check")
    job = cron.jobs.create_job(**kw)
    cron.jobs.mark_job_run(job["id"], True)
    return cron.jobs.get_job(job["id"])


def _runs(cron, job, count=3, tools=("terminal",), command="df -h", reply="Disk: OK", ended=True, start=0, path="report.md",
          told=None, result="disk is 40% full"):
    for i in range(start, start + count):
        sid = f"cron_{job['id']}_20261201_{i:06d}"
        cron.db.create_session(sid, "cron")
        calls = [
            {"id": f"c{n}", "type": "function", "function": {"name": t, "arguments": json.dumps({"command": f"{command} #{i}", "path": path})}}
            for n, t in enumerate(tools)
        ]
        cron.db.append_message(sid, "user", told or job["prompt"])
        cron.db.append_message(sid, "assistant", "", tool_calls=calls)
        for n, _ in enumerate(tools):
            cron.db.append_message(sid, "tool", result, tool_call_id=f"c{n}")
        cron.db.append_message(sid, "assistant", reply)
        if ended:
            cron.db.end_session(sid, "cron_complete")


def _says(text):
    asked = []

    def call(messages):
        asked.append(messages)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], usage=None, model="m")

    call.asked = asked
    return call


def _drafted(cron, code=SCRIPT, **kw):
    job = _job(cron, **kw)
    _runs(cron, job)
    cron.to_script.draft(job, cron.db, call=_says(f"```python\n{code}```"))
    return job


# ── Which jobs are suggested ─────────────────────────────────────────────


def test_a_job_that_only_runs_and_reads_is_suggested(cron):
    job = _job(cron)
    _runs(cron, job, tools=("terminal", "read_file"))
    (offer,) = cron.to_script.offers(cron.db)
    assert (offer.job_id, offer.runs) == (job["id"], 3)


def test_commands_need_not_be_the_same_each_time(cron):
    job = _job(cron)
    _runs(cron, job, count=2)
    _runs(cron, job, count=2, command="du -sh /", start=2)
    assert [o.job_id for o in cron.to_script.offers(cron.db)] == [job["id"]]


@pytest.mark.parametrize("tool", ["web_search", "vision_analyze", "delegate_task", "some_mcp_tool"])
def test_one_run_that_did_more_rules_a_job_out(cron, tool):
    job = _job(cron)
    _runs(cron, job, count=3)
    _runs(cron, job, count=1, tools=("terminal", tool), start=3)
    assert cron.to_script.offers(cron.db) == []
    assert tool in cron.to_script.unsuited(job, cron.db)


def test_too_few_finished_runs_are_not_enough(cron):
    job = _job(cron)
    _runs(cron, job, count=2)
    _runs(cron, job, count=4, ended=False, start=2)
    assert cron.to_script.offers(cron.db) == []


@pytest.mark.parametrize("path, suggested", [("/tmp/check.py", True), ("state.json", True), ("report.md", False), ("notes", False)])
@pytest.mark.parametrize("tool", ["write_file", "patch"])
def test_saving_code_or_data_is_routine_and_writing_text_is_not(cron, tool, path, suggested):
    job = _job(cron)
    _runs(cron, job, tools=("terminal", tool), path=path)
    assert bool(cron.to_script.offers(cron.db)) is suggested


@pytest.mark.parametrize("idle, suggested", [(1, True), (2, False)])
def test_a_rare_run_without_commands_does_not_rule_a_job_out(cron, idle, suggested):
    job = _job(cron)
    _runs(cron, job, count=3)
    _runs(cron, job, count=idle, tools=(), start=3)
    assert bool(cron.to_script.offers(cron.db)) is suggested


def test_runs_without_any_tool_are_the_models_own_work(cron):
    job = _job(cron)
    _runs(cron, job, tools=())
    assert cron.to_script.offers(cron.db) == []


def test_a_job_that_runs_once_is_not_suggested(cron):
    job = _job(cron)
    _runs(cron, job)
    assert cron.to_script.unsuited({**job, "schedule": {"kind": "once"}}, cron.db) == "it does not repeat"


def test_a_run_long_enough_to_be_compressed_is_no_routine(cron):
    job = _job(cron)
    _runs(cron, job, count=3)
    _runs(cron, job, count=1, ended=False, start=3)
    cron.db.end_session(f"cron_{job['id']}_20261201_000003", "compression")
    assert cron.to_script.offers(cron.db) == []


def test_code_that_calls_the_web_tools_rules_a_job_out(cron):
    job = _job(cron)
    _runs(cron, job, tools=("execute_code",), command="from janus_tools import web_search")
    assert "web_search" in cron.to_script.unsuited(job, cron.db)


def test_a_job_that_reads_another_jobs_output_is_not_suggested(cron):
    """A script is not given that output."""
    job = _job(cron, context_from=[_job(cron, name="Source")["id"]])
    _runs(cron, job)
    assert cron.to_script.offers(cron.db) == []


@pytest.mark.parametrize("kind", ["script", "paused", "failed"])
def test_jobs_that_are_never_suggested(cron, kind):
    (cron.home / "scripts" / "a.py").write_text(SCRIPT, encoding="utf-8")
    job = _job(cron, **({"script": "a.py"} if kind == "script" else {}))
    if kind == "paused":
        cron.jobs.pause_job(job["id"])
    if kind == "failed":
        cron.jobs.mark_job_run(job["id"], False, "boom")
    _runs(cron, job)
    assert cron.to_script.offers(cron.db) == []


# ── The draft ────────────────────────────────────────────────────────────


def test_a_draft_is_kept_out_of_the_library_and_changes_no_job(cron):
    job = _drafted(cron)
    assert cron.to_script.draft_path(job["id"]).read_text(encoding="utf-8") == SCRIPT
    assert list((cron.home / "scripts").iterdir()) == []
    assert cron.jobs.get_job(job["id"])["no_agent"] is False


def test_the_model_sees_the_task_the_commands_and_the_replies_without_secrets(cron):
    job = _job(cron)
    key = "sk-proj-" + "a1B2" * 12
    _runs(cron, job, command=f"OPENAI_API_KEY={key} df -h", reply="Disk: OK today")
    call = _says(f"```python\n{SCRIPT}```")
    cron.to_script.draft(job, cron.db, call=call)
    sent = json.dumps(call.asked)
    assert "Check the disk" in sent and "df -h" in sent and "Disk: OK today" in sent
    assert key not in sent


def test_the_model_gets_the_whole_of_what_a_run_was_told(cron):
    """Instructions in the job's skills come with the run's first message."""
    job = _job(cron, skills=["disk-rules"])
    rules = "x" * 30_000 + " Say ISSUE from 85 percent."
    _runs(cron, job, told=f"{rules}\n\n{job['prompt']}")
    call = _says(f"```python\n{SCRIPT}```")
    cron.to_script.draft(job, cron.db, call=call)
    assert "Say ISSUE from 85 percent." in json.dumps(call.asked)


def test_the_model_gets_the_whole_of_a_skill_a_run_opened(cron):
    job = _job(cron)
    _runs(cron, job, tools=("skill_view",), result="x" * 30_000 + " Never touch /data.")
    call = _says(f"```python\n{SCRIPT}```")
    cron.to_script.draft(job, cron.db, call=call)
    assert json.dumps(call.asked).count("Never touch /data.") == 1


def test_instructions_too_long_to_send_whole_are_not_cut(cron):
    job = _job(cron)
    _runs(cron, job, told="x" * 500_000)
    call = _says(f"```python\n{SCRIPT}```")
    with pytest.raises(cron.to_script.NoScript, match="too long"):
        cron.to_script.draft(job, cron.db, call=call)
    assert call.asked == []


def test_the_model_can_say_the_job_needs_it(cron):
    job = _job(cron)
    _runs(cron, job)
    with pytest.raises(cron.to_script.NoScript, match="it weighs the news"):
        cron.to_script.draft(job, cron.db, call=_says("NEEDS THE MODEL: it weighs the news"))
    assert not cron.to_script.draft_path(job["id"]).exists()


@pytest.mark.parametrize("answer", ["", "here you go", "```python\nprint(\n```", "```python\n```"])
def test_an_answer_that_is_no_script_is_not_saved(cron, answer):
    job = _job(cron)
    _runs(cron, job)
    with pytest.raises(cron.to_script.NoScript):
        cron.to_script.draft(job, cron.db, call=_says(answer))
    assert not cron.to_script.draft_path(job["id"]).exists()


def test_a_draft_that_restarts_the_gateway_is_refused(cron):
    job = _job(cron)
    _runs(cron, job)
    code = 'import os\nos.system("janus gateway restart")\n'
    with pytest.raises(cron.to_script.NoScript, match="gateway"):
        cron.to_script.draft(job, cron.db, call=_says(f"```python\n{code}```"))


def test_no_model_is_asked_about_an_unsuited_job(cron):
    job = _job(cron)
    _runs(cron, job, tools=("web_search",))
    call = _says(f"```python\n{SCRIPT}```")
    with pytest.raises(cron.to_script.NoScript, match="web_search"):
        cron.to_script.draft(job, cron.db, call=call)
    assert call.asked == []


# ── Trial, switch, and back ──────────────────────────────────────────────


def test_a_tried_draft_can_be_approved_and_the_job_runs_it(cron):
    job = _drafted(cron)
    assert cron.to_script.try_draft(job) == (True, "Disk: OK")
    name = cron.to_script.approve(job)
    switched = cron.jobs.get_job(job["id"])
    assert (switched["no_agent"], switched["script"]) == (True, name)
    from cron.scheduler import run_job

    ok, _, reply, error = run_job(switched)
    assert (ok, reply, error) == (True, "Disk: OK", None)


def test_an_untried_failed_or_changed_draft_is_not_approved(cron):
    job = _drafted(cron)
    with pytest.raises(cron.to_script.NoScript, match="--try"):
        cron.to_script.approve(job)
    path = cron.to_script.draft_path(job["id"])
    path.write_text("raise SystemExit(1)\n", encoding="utf-8")
    assert cron.to_script.try_draft(job)[0] is False
    with pytest.raises(cron.to_script.NoScript, match="--try"):
        cron.to_script.approve(job)
    path.write_text(SCRIPT, encoding="utf-8")
    assert cron.to_script.try_draft(job)[0] is True
    path.write_text(SCRIPT + "print('more')\n", encoding="utf-8")
    with pytest.raises(cron.to_script.NoScript, match="--try"):
        cron.to_script.approve(job)
    assert cron.jobs.get_job(job["id"])["no_agent"] is False


def test_a_failed_trial_takes_back_an_earlier_good_one(cron):
    flag = cron.home / "fail"
    job = _drafted(cron, code=f'import os, sys\nsys.exit(os.path.exists({str(flag)!r}))\n')
    assert cron.to_script.try_draft(job)[0] is True
    flag.touch()
    assert cron.to_script.try_draft(job)[0] is False
    with pytest.raises(cron.to_script.NoScript, match="--try"):
        cron.to_script.approve(job)


def test_approving_never_overwrites_a_script(cron):
    mine = cron.home / "scripts" / "disk-check.py"
    mine.write_text("# mine\n", encoding="utf-8")
    job = _drafted(cron)
    cron.to_script.try_draft(job)
    name = cron.to_script.approve(job)
    assert name != mine.name and (cron.home / "scripts" / name).is_file()
    assert mine.read_text(encoding="utf-8") == "# mine\n"


def test_undo_gives_the_job_back_to_the_model(cron):
    job = _drafted(cron)
    cron.to_script.try_draft(job)
    name = cron.to_script.approve(job)
    assert cron.to_script.undo(cron.jobs.get_job(job["id"])) is True
    back = cron.jobs.get_job(job["id"])
    assert (back["no_agent"], back["script"], back["prompt"]) == (False, None, job["prompt"])
    assert (cron.home / "scripts" / name).is_file()
    assert cron.to_script.undo(back) is False


def test_undo_leaves_a_script_job_of_the_users_own_alone(cron):
    (cron.home / "scripts" / "a.py").write_text(SCRIPT, encoding="utf-8")
    job = _job(cron, prompt=None, script="a.py", no_agent=True)
    assert cron.to_script.undo(job) is False
    assert cron.jobs.get_job(job["id"])["no_agent"] is True


# ── A job pinned to another profile ──────────────────────────────────────


def test_a_profile_job_uses_that_profiles_history_and_scripts(cron, monkeypatch, capsys):
    from cron.scheduler import run_job
    from janus_state import SessionDB

    other = cron.home / "profiles" / "support"
    (other / "scripts").mkdir(parents=True)
    job = _job(cron, profile="support")
    _job(cron, name="No history")
    db = SessionDB(other / "state.db")
    _runs(SimpleNamespace(db=db), job)
    db.close()

    assert _cli(cron) == 0
    assert job["id"] in capsys.readouterr().out
    code = 'import os\nprint(os.environ["JANUS_HOME"])\n'
    monkeypatch.setattr(cron.to_script, "_call_model", _says(f"```python\n{code}```"))
    assert _cli(cron, job_id=job["id"]) == 0
    assert _cli(cron, job_id=job["id"], try_draft=True) == 0
    assert str(other) in capsys.readouterr().out
    name = cron.to_script.approve(job)
    assert (other / "scripts" / name).is_file()
    assert not (cron.home / "scripts" / name).exists()
    ok, _, reply, _ = run_job(cron.jobs.get_job(job["id"]))
    assert (ok, reply) == (True, str(other))


# ── The command line ─────────────────────────────────────────────────────


def _cli(cron, **kw):
    from janus_cli.cron import cron_command

    args = {"cron_command": "suggest", "job_id": None, "try_draft": False, "approve": False, "undo": False, **kw}
    return cron_command(SimpleNamespace(**args))


def test_the_list_names_the_job_and_the_next_step(cron, capsys):
    job = _job(cron)
    _runs(cron, job)
    assert _cli(cron) == 0
    out = capsys.readouterr().out
    assert job["id"] in out and "Disk check" in out and "janus cron suggest" in out


def test_without_any_history_the_command_says_so(cron, capsys):
    cron.db.close()
    for path in cron.home.glob("state.db*"):
        path.unlink()
    assert _cli(cron) == 1
    assert "could not be read" in capsys.readouterr().out


def test_approving_needs_a_person_at_the_terminal(cron, capsys, monkeypatch):
    job = _drafted(cron)
    cron.to_script.try_draft(job)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    assert _cli(cron, job_id=job["id"], approve=True) == 1
    assert cron.jobs.get_job(job["id"])["no_agent"] is False
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert _cli(cron, job_id=job["id"], approve=True) == 1
    assert cron.jobs.get_job(job["id"])["no_agent"] is False
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    assert _cli(cron, job_id=job["id"], approve=True) == 0
    assert cron.jobs.get_job(job["id"])["no_agent"] is True


def test_an_untried_draft_is_refused_before_any_question(cron, capsys, monkeypatch):
    job = _drafted(cron)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked about a draft that cannot be approved"))
    assert _cli(cron, job_id=job["id"], approve=True) == 1
    assert "--try" in capsys.readouterr().out


@pytest.mark.parametrize("leaving", [EOFError, KeyboardInterrupt])
def test_leaving_the_question_is_a_no(cron, monkeypatch, leaving):
    def leave(*_):
        raise leaving

    job = _drafted(cron)
    cron.to_script.try_draft(job)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", leave)
    assert _cli(cron, job_id=job["id"], approve=True) == 1
    assert cron.jobs.get_job(job["id"])["no_agent"] is False


@pytest.mark.parametrize("on", [True, False])
def test_cron_list_mentions_suggestions_only_when_asked_to(cron, capsys, monkeypatch, on):
    from janus_cli.cron import cron_list

    monkeypatch.setenv("JANUS_FLAG_SCRIPTS__SUGGEST_CRON", "1" if on else "0")
    _runs(cron, _job(cron))
    cron_list()
    assert ("janus cron suggest" in capsys.readouterr().out) is on


def test_the_drafting_model_can_be_chosen():
    from janus_cli.config import DEFAULT_CONFIG
    from janus_cli.main import _AUX_TASKS

    assert "cron_script" in DEFAULT_CONFIG["auxiliary"]
    assert "cron_script" in {key for key, _, _ in _AUX_TASKS}
