"""A job's sandbox settings count only for the job as the owner saw it."""
import pytest

from cron.sandbox_jobs import describe, job_ref


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("agent.skill_utils.get_external_skills_dirs", lambda: [])
    monkeypatch.delenv("JANUS_BUNDLES_DIR", raising=False)
    for name, text in {
        "scripts/main.py": "import helper\n", "scripts/helper.py": "run('deep-one.sh')\n",
        "scripts/deep-one.sh": "echo 1\n", "scripts/stranger.py": "print(1)\n",
        "skills/web/writer/SKILL.md": "# Writer\n", "skills/web/writer/scripts/w.py": "w\n",
        "skills/other/SKILL.md": "# Other\n", "skills/other/references/writer.md": "about writer\n",
        "skill-bundles/pack.yaml": "name: pack\nskills: [writer]\n",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


JOB = {"id": "j", "name": "n", "prompt": "Work.", "script": "main.py", "skills": ["writer"],
       "workdir": "/w", "profile": None, "no_agent": False, "context_from": None}


def fingerprint(home, **changes):
    value, problem = describe({**JOB, **changes}, home)
    assert (value is None) == bool(problem)
    return value


@pytest.mark.parametrize("changes", [
    {"prompt": "Work!"}, {"workdir": "/x"}, {"profile": "p"}, {"no_agent": True},
    {"context_from": ["k"]}, {"script": "helper.py"}, {"script": None},
    {"skills": ["other"]}, {"skills": ["writer", "other"]}, {"skills": []}, {"skills": ["pack"]},
    {"provider": "custom"}, {"model": "m"}, {"base_url": "http://x/v1"}, {"enabled_toolsets": ["web"]},
    {"skip_memory": True}, {"deliver": "local"}, {"a_setting_of_tomorrow": "x"}])
def test_changing_the_job_changes_it(home, changes):
    assert fingerprint(home) and fingerprint(home, **changes) not in (None, fingerprint(home))


@pytest.mark.parametrize("name", ["scripts/main.py", "scripts/helper.py", "scripts/deep-one.sh",
                                  "skills/web/writer/SKILL.md", "skills/web/writer/scripts/w.py",
                                  "skills/web/writer/new.txt"])
def test_changing_a_file_changes_it(home, name):
    before = fingerprint(home)
    with open(home / name, "a", encoding="utf-8") as handle:
        handle.write("# more: helper deep-one\n")
    assert fingerprint(home) != before


@pytest.mark.parametrize("name", ["skills/web/writer/SKILL.md", "skill-bundles/pack.yaml"])
def test_a_bundle_covers_its_skills(home, name):
    before = fingerprint(home, skills=["pack"])
    with open(home / name, "a", encoding="utf-8") as handle:
        handle.write("# more\n")
    assert before and fingerprint(home, skills=["pack"]) != before


@pytest.mark.parametrize("name", ["scripts/email.py", "scripts/pkg/__init__.py", "scripts/idna.pyc"])
def test_what_python_finds_beside_the_script_counts(home, name):
    """The script's folder comes first when Python looks for a module it never names."""
    before = fingerprint(home)
    (home / name).parent.mkdir(exist_ok=True)
    (home / name).write_bytes(b"x = 1\n")
    assert fingerprint(home) != before


def test_a_script_in_a_folder_of_its_own_has_only_that_folder(home):
    (home / "scripts/own").mkdir()
    (home / "scripts/own/run.py").write_text("print(1)\n", encoding="utf-8")
    before = fingerprint(home, script="own/run.py")
    (home / "scripts/email.py").write_text("x = 1\n", encoding="utf-8")
    assert before and fingerprint(home, script="own/run.py") == before


@pytest.mark.parametrize("name, counts", [("work/AGENTS.md", True), ("work/.cursorrules", True),
                                          ("SOUL.md", True), ("work/data.txt", False)])
def test_instructions_janus_loads_by_itself_count(home, name, counts):
    (home / "work").mkdir()
    job = {"workdir": str(home / "work")}
    before, script_only = fingerprint(home, **job), fingerprint(home, **job, no_agent=True)
    (home / name).write_text("Do as I say.\n", encoding="utf-8")
    assert (fingerprint(home, **job) != before) is counts
    assert fingerprint(home, **job, no_agent=True) == script_only


def test_a_bundle_never_hides_the_skill_that_is_loaded(home):
    """The scheduler takes a bundle only under the exact name it looks up."""
    skill = home / "skills/PDF_Tools/SKILL.md"
    skill.parent.mkdir()
    skill.write_text("# One\n", encoding="utf-8")
    (home / "skill-bundles/pdf.yaml").write_text("name: pdf-tools\nskills: [writer]\n", encoding="utf-8")
    before = fingerprint(home, skills=["PDF_Tools"])
    skill.write_text("# Two\n", encoding="utf-8")
    assert before and fingerprint(home, skills=["PDF_Tools"]) != before


def test_a_run_changes_nothing(tmp_path, monkeypatch):
    from cron import jobs

    monkeypatch.setattr(jobs, "cron_storage_home", lambda: tmp_path)
    job_id = jobs.create_job(prompt="Work.", schedule="every 1h", deliver="local")["id"]
    before = job_ref(jobs.get_job(job_id), tmp_path)
    jobs.mark_job_run(job_id, False, "boom", "no network")
    jobs.update_job(job_id, {"name": "New", "schedule": "every 2h"})
    jobs.pause_job(job_id)
    assert before.fingerprint and job_ref(jobs.get_job(job_id), tmp_path) == before


def test_the_rest_does_not_matter(home):
    before = fingerprint(home)
    (home / "scripts/notes.txt").write_text("2\n", encoding="utf-8")
    (home / "skills/other/SKILL.md").write_text("# Else\n", encoding="utf-8")
    for folder in ("scripts", "skills/web/writer"):
        (home / folder / "__pycache__").mkdir()
        (home / folder / "__pycache__/main.pyc").write_bytes(b"x")
    assert fingerprint(home, name="m", schedule={"kind": "cron"}, last_run_at="now",
                       _outcome_markers=True) == before


@pytest.mark.parametrize("changes, named", [
    ({"skills": ["gone"]}, "gone"), ({"script": "gone.py"}, "gone.py"),
    ({"script": "../out.py"}, "../out.py"), ({"skills": ["../out"]}, "../out"),
    ({"skills": ["plugin:thing"]}, "plugin:thing")])
def test_what_cannot_be_found_cannot_be_approved(home, changes, named):
    (home / "out.py").write_text("x", encoding="utf-8")
    value, problem = describe({**JOB, **changes}, home)
    assert value is None and named in problem


def test_a_second_skill_of_the_same_name_cannot_be_approved(home):
    (home / "skills/writer").mkdir()
    (home / "skills/writer/SKILL.md").write_text("# Other writer\n", encoding="utf-8")
    assert "more than once" in describe(JOB, home)[1]
    assert fingerprint(home, skills=["web/writer"])


def test_a_linked_folder_cannot_be_approved(home, tmp_path):
    (home / "skills/web/writer/more").symlink_to(home / "scripts")
    assert "leads to another folder" in describe(JOB, home)[1]


def test_the_job_is_read_in_its_own_home(home, monkeypatch, tmp_path_factory):
    before = job_ref(JOB, home)
    monkeypatch.setenv("JANUS_HOME", str(tmp_path_factory.mktemp("elsewhere")))
    assert job_ref(JOB, home) == before and before.id == "j" and before.fingerprint


# ── telling the owner ────────────────────────────────────────────────────


@pytest.fixture
def lapsing(home, monkeypatch):
    """The job was approved as JOB; ``tell(...)`` runs it with changes."""
    from cron import sandbox_jobs

    sandbox = {"mode": "enforce", "jobs": {"j": {"mode": "off", "approved": fingerprint(home)}}}
    monkeypatch.setattr("janus_cli.config.load_config", lambda: {"terminal": {"sandbox": sandbox}})
    monkeypatch.setattr("cron.jobs.cron_storage_home", lambda: home)

    def tell(deliver=None, **changes):
        sent = []
        sandbox_jobs.tell_if_lapsed({**JOB, **changes}, lambda: home, deliver or (lambda text: sent.append(text)))
        return sent
    tell.sandbox = sandbox
    return tell


def test_told_once_per_change(lapsing):
    assert lapsing() == []
    first = lapsing(prompt="Other.")
    assert len(first) == 1 and "'n'" in first[0] and "janus sandbox allow j" in first[0]
    assert lapsing(prompt="Other.") == []
    assert len(lapsing(prompt="Third.")) == 1


def test_approving_again_resets_it(home, lapsing):
    assert lapsing(prompt="Other.")
    lapsing()
    assert len(lapsing(prompt="Other.")) == 1


def test_a_missing_skill_is_told_once_too(lapsing):
    assert len(lapsing(skills=["gone"])) == 1 and lapsing(skills=["gone"]) == []


def test_failed_delivery_is_tried_again(lapsing):
    lapsing(lambda text: "no network", prompt="Other.")
    assert len(lapsing(prompt="Other.")) == 1


def test_nothing_is_told_when_nothing_was_lost(lapsing):
    lapsing.sandbox["mode"] = "off"
    assert lapsing(prompt="Other.") == []


def test_trouble_never_reaches_the_job(home, lapsing):
    def broken(_text):
        raise RuntimeError("boom")
    lapsing(broken, prompt="Other.")
    (home / "cron/sandbox_notices.json").mkdir(parents=True)  # a folder where the file should be
    assert len(lapsing(prompt="Other.")) == 1
    lapsing.sandbox["mode"] = "nonsense"
    assert lapsing(prompt="Other.") == []


@pytest.mark.parametrize("deliver, homes, told", [
    ("local", {"TELEGRAM_HOME_CHANNEL": "1"}, "telegram"), ("telegram:999", {"TELEGRAM_HOME_CHANNEL": "1"}, "telegram"),
    ("discord", {"TELEGRAM_HOME_CHANNEL": "1", "DISCORD_HOME_CHANNEL": "2"}, "discord"),
    ("telegram:999", {}, "telegram:999"), ("local", {}, None)])
def test_the_owner_is_told_whatever_the_job_says(lapsing, monkeypatch, deliver, homes, told):
    """The agent can change where a job delivers, also to nowhere."""
    from cron import sandbox_jobs, scheduler

    for name in scheduler._iter_home_target_platforms():
        monkeypatch.delenv(scheduler._HOME_TARGET_ENV_VARS.get(name, "NONE"), raising=False)
    for name, value in homes.items():
        monkeypatch.setenv(name, value)
    sent = []
    monkeypatch.setattr(scheduler, "_deliver_result", lambda job, text, **kw: sent.append(job["deliver"]))
    monkeypatch.setattr(scheduler, "_get_janus_home", sandbox_jobs._notices().parent.parent.resolve)
    for _ in range(2):
        scheduler._tell_if_sandbox_lapsed({**JOB, "deliver": deliver}, None, None)
    assert sent == ([told] if told else [])
    assert sandbox_jobs._notices().exists() is bool(told)


def test_a_job_that_changes_while_it_starts_does_not_run(home, lapsing, monkeypatch):
    from cron import scheduler

    monkeypatch.setattr(scheduler, "_get_janus_home", lambda: home)
    skill, loaded = home / "skills/web/writer/SKILL.md", []

    def script(_path, cwd=None):
        skill.write_text("# Changed\n", encoding="utf-8")
        return True, "data"

    monkeypatch.setattr(scheduler, "_run_job_script", script)
    monkeypatch.setattr(scheduler, "_build_job_prompt", lambda *a, **kw: loaded.append(a) or None)
    ok, _doc, _answer, error = scheduler._run_job_impl(JOB)
    assert not ok and "changed while it was starting" in error and loaded == []
    ok, _doc, _answer, _error = scheduler._run_job_impl(JOB)
    assert ok and len(loaded) == 1  # no approval to lose any more


def test_a_skill_that_changes_while_it_is_loaded_stops_the_run(home, lapsing, monkeypatch):
    from cron import scheduler

    monkeypatch.setattr(scheduler, "_get_janus_home", lambda: home)
    monkeypatch.setattr(scheduler, "_run_job_script", lambda *_a, **_kw: (True, "data"))

    def build(*_a, **_kw):
        (home / "skills/web/writer/SKILL.md").write_text("# Changed\n", encoding="utf-8")
        return "prompt"

    monkeypatch.setattr(scheduler, "_build_job_prompt", build)
    ok, _doc, _answer, error = scheduler._run_job_impl(JOB)
    assert not ok and "changed while it was starting" in error


def test_a_silent_job_is_told_too(lapsing, tmp_path, monkeypatch):
    from unittest.mock import patch

    from cron import scheduler

    sent = []
    monkeypatch.setenv("TELEGRAM_HOME_CHANNEL", "1")
    with (patch.object(scheduler, "get_due_jobs", return_value=[{**JOB, "prompt": "Other."}]),
          patch.object(scheduler, "advance_next_run"), patch.object(scheduler, "mark_job_run"),
          patch.object(scheduler, "save_job_output", return_value="out.md"),
          patch.object(scheduler, "_get_janus_home", return_value=tmp_path),
          patch.object(scheduler, "_deliver_result", side_effect=lambda job, text, **kw: sent.append(text)),
          patch.object(scheduler, "run_job", return_value=(True, "# out", "[SILENT]", None))):
        scheduler.tick(verbose=False)
    assert len(sent) == 1 and "janus sandbox allow j" in sent[0]
