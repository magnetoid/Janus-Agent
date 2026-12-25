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
    {"skills": ["other"]}, {"skills": ["writer", "other"]}, {"skills": []}, {"skills": ["pack"]}])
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


def test_the_rest_does_not_matter(home):
    before = fingerprint(home)
    (home / "scripts/stranger.py").write_text("print(2)\n", encoding="utf-8")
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
    (home / "cron").write_text("a file where the folder should be", encoding="utf-8")
    assert len(lapsing(prompt="Other.")) == 1
    lapsing.sandbox["mode"] = "nonsense"
    assert lapsing(prompt="Other.") == []


def test_a_silent_job_is_told_too(lapsing, tmp_path):
    from unittest.mock import patch

    from cron import scheduler

    sent = []
    with (patch.object(scheduler, "get_due_jobs", return_value=[{**JOB, "prompt": "Other."}]),
          patch.object(scheduler, "advance_next_run"), patch.object(scheduler, "mark_job_run"),
          patch.object(scheduler, "save_job_output", return_value="out.md"),
          patch.object(scheduler, "_get_janus_home", return_value=tmp_path),
          patch.object(scheduler, "_deliver_result", side_effect=lambda job, text, **kw: sent.append(text)),
          patch.object(scheduler, "run_job", return_value=(True, "# out", "[SILENT]", None))):
        scheduler.tick(verbose=False)
    assert len(sent) == 1 and "janus sandbox allow j" in sent[0]
