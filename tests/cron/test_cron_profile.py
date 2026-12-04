"""Tests for per-job profile support in cron jobs.

Covers data-layer validation/storage, cronjob tool plumbing, scheduler runtime
JANUS_HOME scoping, how tick() dispatches profile and workdir jobs, and the
job process that profile jobs and agent workdir jobs run in.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


@pytest.fixture()
def isolated_cron_profile_home(tmp_path, monkeypatch):
    """Create an isolated Janus root with a named profile and temp cron store."""
    root = tmp_path / "janus-root"
    profile_home = root / "profiles" / "support"
    profile_home.mkdir(parents=True)
    (root / "cron").mkdir(parents=True)

    monkeypatch.setenv("JANUS_HOME", str(root))
    monkeypatch.setattr("cron.jobs.CRON_DIR", root / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", root / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", root / "cron" / "output")

    return root, profile_home


class TestNormalizeProfile:
    def test_none_and_empty_return_none(self, isolated_cron_profile_home):
        from cron.jobs import _normalize_profile

        assert _normalize_profile(None) is None
        assert _normalize_profile("") is None
        assert _normalize_profile("   ") is None

    def test_default_profile_is_valid_and_normalized(self, isolated_cron_profile_home):
        from cron.jobs import _normalize_profile

        assert _normalize_profile("Default") == "default"

    def test_named_profile_must_exist_and_is_normalized(self, isolated_cron_profile_home):
        from cron.jobs import _normalize_profile

        assert _normalize_profile("Support") == "support"

    def test_invalid_profile_name_is_rejected(self, isolated_cron_profile_home):
        from cron.jobs import _normalize_profile

        with pytest.raises(ValueError):
            _normalize_profile("invalid!")

    def test_missing_named_profile_is_rejected(self, isolated_cron_profile_home):
        from cron.jobs import _normalize_profile

        with pytest.raises(FileNotFoundError):
            _normalize_profile("missing")


class TestCreateAndUpdateJobProfile:
    def test_create_stores_profile_id(self, isolated_cron_profile_home):
        from cron.jobs import create_job, get_job

        job = create_job(prompt="hello", schedule="every 1h", profile="Support")
        stored = get_job(job["id"])

        assert stored is not None
        assert stored["profile"] == "support"

    def test_create_without_profile_preserves_old_behaviour(self, isolated_cron_profile_home):
        from cron.jobs import create_job, get_job

        job = create_job(prompt="hello", schedule="every 1h")
        stored = get_job(job["id"])

        assert stored is not None
        assert stored.get("profile") is None

    def test_create_accepts_explicit_default(self, isolated_cron_profile_home):
        from cron.jobs import create_job, get_job

        job = create_job(prompt="hello", schedule="every 1h", profile="default")
        stored = get_job(job["id"])

        assert stored is not None
        assert stored["profile"] == "default"

    def test_update_sets_and_clears_profile(self, isolated_cron_profile_home):
        from cron.jobs import create_job, get_job, update_job

        job = create_job(prompt="x", schedule="every 1h")
        update_job(job["id"], {"profile": "Support"})
        stored = get_job(job["id"])
        assert stored is not None
        assert stored["profile"] == "support"

        update_job(job["id"], {"profile": ""})
        stored = get_job(job["id"])
        assert stored is not None
        assert stored["profile"] is None

    def test_update_rejects_missing_profile(self, isolated_cron_profile_home):
        from cron.jobs import create_job, update_job

        job = create_job(prompt="x", schedule="every 1h")
        with pytest.raises(FileNotFoundError):
            update_job(job["id"], {"profile": "missing"})


class TestCronjobToolProfile:
    def test_create_and_list_with_profile(self, isolated_cron_profile_home):
        from tools.cronjob_tools import cronjob

        created = json.loads(
            cronjob(
                action="create",
                prompt="hi",
                schedule="every 1h",
                profile="Support",
            )
        )
        assert created["success"] is True
        assert created["job"]["profile"] == "support"

        listing = json.loads(cronjob(action="list"))
        assert listing["jobs"][0]["profile"] == "support"

    def test_update_clears_profile_with_empty_string(self, isolated_cron_profile_home):
        from tools.cronjob_tools import cronjob

        created = json.loads(
            cronjob(
                action="create",
                prompt="hi",
                schedule="every 1h",
                profile="Support",
            )
        )
        updated = json.loads(
            cronjob(action="update", job_id=created["job_id"], profile="")
        )

        assert updated["success"] is True
        assert "profile" not in updated["job"]

    def test_schema_advertises_profile(self):
        from tools.cronjob_tools import CRONJOB_SCHEMA

        assert "profile" in CRONJOB_SCHEMA["parameters"]["properties"]
        desc = CRONJOB_SCHEMA["parameters"]["properties"]["profile"]["description"]
        desc_lower = desc.lower()
        assert "janus profile" in desc_lower
        assert "subprocess of its own" in desc_lower
        assert "context-local" not in desc_lower
        assert "temporarily sets janus_home" not in desc_lower


class TestRunJobProfileContext:
    @staticmethod
    def _install_agent_stubs(monkeypatch, observed: dict):
        import sys
        import cron.scheduler as sched

        class FakeAgent:
            def __init__(self, **kwargs):
                from janus_constants import get_janus_home

                observed["env_home_during_init"] = os.environ.get("JANUS_HOME")
                observed["profile_env_only_during_init"] = os.environ.get(
                    "JANUS_PROFILE_TEST_ONLY"
                )
                observed["profile_env_shared_during_init"] = os.environ.get(
                    "JANUS_PROFILE_TEST_SHARED"
                )
                observed["janus_home_during_init"] = str(get_janus_home())
                observed["scheduler_home_during_init"] = str(sched._get_janus_home())
                observed["skip_context_files"] = kwargs.get("skip_context_files")

            def run_conversation(self, *_a, **_kw):
                from janus_constants import get_janus_home

                observed["env_home_during_run"] = os.environ.get("JANUS_HOME")
                observed["profile_env_only_during_run"] = os.environ.get(
                    "JANUS_PROFILE_TEST_ONLY"
                )
                observed["profile_env_shared_during_run"] = os.environ.get(
                    "JANUS_PROFILE_TEST_SHARED"
                )
                observed["janus_home_during_run"] = str(get_janus_home())
                observed["scheduler_home_during_run"] = str(sched._get_janus_home())
                return {"final_response": "done", "messages": []}

            def get_activity_summary(self):
                return {"seconds_since_activity": 0.0}

            def close(self):
                observed["closed"] = True

        fake_mod = type(sys)("run_agent")
        fake_mod.AIAgent = FakeAgent
        monkeypatch.setitem(sys.modules, "run_agent", fake_mod)

        from janus_cli import runtime_provider as runtime_provider

        monkeypatch.setattr(
            runtime_provider,
            "resolve_runtime_provider",
            lambda **_kw: {
                "provider": "test",
                "api_key": "test-key",
                "base_url": "http://test.local",
                "api_mode": "chat_completions",
            },
        )

        monkeypatch.setattr(sched, "_build_job_prompt", lambda job, prerun_script=None: "hi")
        monkeypatch.setattr(sched, "_resolve_origin", lambda job: None)
        monkeypatch.setattr(sched, "_resolve_delivery_target", lambda job: None)
        monkeypatch.setattr(sched, "_resolve_cron_enabled_toolsets", lambda job, cfg: None)
        monkeypatch.setattr(sched, "_janus_home", None)
        monkeypatch.setenv("JANUS_CRON_TIMEOUT", "0")

        import dotenv

        def fake_load_dotenv(path, *_a, **_kw):
            observed.setdefault("dotenv_paths", []).append(str(path))
            return True

        monkeypatch.setattr(dotenv, "load_dotenv", fake_load_dotenv)

    def test_no_agent_profile_uses_profile_scripts_dir_and_restores_env(
        self, isolated_cron_profile_home, monkeypatch
    ):
        """Runs the real job process (python -P -c ... cron.profile_job)."""
        import cron.scheduler as sched

        root, profile_home = isolated_cron_profile_home
        scripts_dir = profile_home / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "print_home.py").write_text(
            "import os\nprint(os.environ.get('JANUS_HOME', ''))\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(sched, "_janus_home", None)

        job = {
            "id": "script1",
            "name": "profile-script",
            "profile": "support",
            "script": "print_home.py",
            "no_agent": True,
        }

        success, _doc, response, error = sched.run_job(job)

        assert success is True, error
        assert response.strip() == str(profile_home.resolve())
        assert os.environ["JANUS_HOME"] == str(root)
        assert sched._get_janus_home() == root

    def test_job_process_ignores_modules_in_the_working_directory(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        """The scheduler's cwd is wherever the gateway was started. A file
        there named like a module the job imports must not replace it."""
        import cron.scheduler as sched

        _root, profile_home = isolated_cron_profile_home
        scripts_dir = profile_home / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "hello.py").write_text("print('hello')\n", encoding="utf-8")
        project = tmp_path / "some-project"
        project.mkdir()
        (project / "json.py").write_text(
            "raise ImportError('json.py from the working directory')\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(project)
        monkeypatch.setattr(sched, "_janus_home", None)

        job = {
            "id": "cwdmods",
            "name": "cwd-modules",
            "profile": "support",
            "script": "hello.py",
            "no_agent": True,
        }
        success, _doc, response, error = sched.run_job(job)

        assert success is True, error
        assert response.strip() == "hello"

    def test_run_job_without_profile_leaves_janus_home_untouched(
        self, isolated_cron_profile_home, monkeypatch
    ):
        import cron.scheduler as sched

        root, _profile_home = isolated_cron_profile_home
        observed: dict = {}
        self._install_agent_stubs(monkeypatch, observed)

        job = {
            "id": "noprof",
            "name": "no-profile-job",
            "profile": None,
            "schedule_display": "manual",
        }

        success, *_ = sched.run_job(job)

        assert success is True
        assert observed["janus_home_during_init"] == str(root)
        assert os.environ["JANUS_HOME"] == str(root)

    def test_run_job_falls_back_on_missing_runtime_profile(
        self, isolated_cron_profile_home, monkeypatch
    ):
        import cron.scheduler as sched

        root, _profile_home = isolated_cron_profile_home
        observed: dict = {}
        self._install_agent_stubs(monkeypatch, observed)

        job = {
            "id": "missing-profile",
            "name": "missing-profile-job",
            "profile": "missing",
            "schedule_display": "manual",
        }

        # Should succeed with fallback, not raise
        success, _output, response, error = sched.run_job(job)

        assert success is True, f"run_job should fallback, not fail: error={error!r}"
        # Verify it used the default home, not the missing profile
        assert observed["janus_home_during_init"] == str(root)
        assert os.environ["JANUS_HOME"] == str(root)


class TestTickDispatch:
    """tick() runs profile and workdir jobs on the parallel pool, like any job.

    A profile job loads its profile's .env, and an agent workdir job points
    TERMINAL_CWD at its workdir, but each does that in a process of its own
    (see run_job), so nothing in this process needs them to wait their turn.
    JANUS_CRON_MAX_PARALLEL and cron.max_parallel_jobs still cap them.
    """

    def test_profile_and_workdir_jobs_run_alongside_each_other_and_other_jobs(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        import threading
        import cron.scheduler as sched

        due = [
            {"id": "prof-a", "name": "A", "profile": "default"},
            {"id": "prof-b", "name": "B", "profile": "default"},
            {"id": "wd-a", "name": "C", "workdir": str(tmp_path)},
            {"id": "wd-b", "name": "D", "workdir": str(tmp_path)},
            {"id": "plain", "name": "E"},
        ]
        monkeypatch.setattr(sched, "get_due_jobs", lambda: due)
        monkeypatch.setattr(sched, "advance_next_run", lambda *_a, **_kw: None)
        monkeypatch.setattr(sched, "save_job_output", lambda _jid, _o: None)
        monkeypatch.setattr(sched, "mark_job_run", lambda *_a, **_kw: None)
        monkeypatch.setattr(sched, "_deliver_result", lambda *_a, **_kw: None)
        monkeypatch.setenv("JANUS_CRON_MAX_PARALLEL", str(len(due)))

        # Each job waits here until every due job is running at the same time.
        all_running = threading.Barrier(len(due), timeout=5)
        seen: dict = {}
        seen_lock = threading.Lock()

        def fake_run_job(job):
            try:
                all_running.wait()
                together = True
            except threading.BrokenBarrierError:
                together = False
            with seen_lock:
                seen[job["id"]] = (together, threading.current_thread().name)
            return True, "output", "response", None

        monkeypatch.setattr(sched, "run_job", fake_run_job)

        assert sched.tick(verbose=False) == len(due)

        assert sorted(seen) == sorted(job["id"] for job in due)
        alone = sorted(job_id for job_id, (together, _t) in seen.items() if not together)
        assert not alone, f"these jobs waited for others to finish: {alone}"
        # Off the ticker thread, so a long job never holds up the schedule.
        for job_id, (_together, thread_name) in seen.items():
            assert thread_name.startswith("cron-parallel"), (job_id, thread_name)


class TestProfileJobDoesNotLeakIntoConcurrentJobs:
    """A profile job's home must stay inside that job.

    While a profile job runs (in its own process), every other due job in
    the scheduler, and the ticker those jobs copy their context from, must
    still resolve the scheduler's own home: its .env, config.yaml, scripts
    dir, JANUS_HOME for pre-run scripts and tick lock.
    """

    @pytest.mark.parametrize("module_hook", ["unset", "scheduler-root"])
    def test_concurrent_default_job_keeps_scheduler_home(
        self, isolated_cron_profile_home, monkeypatch, tmp_path, module_hook
    ):
        import time
        import cron.scheduler as sched

        root, profile_home = isolated_cron_profile_home
        profile_home = profile_home.resolve()
        # "scheduler-root" exercises the module-level test/emergency hook:
        # pointing it at the scheduler's own home must not stop a profile job
        # from seeing its profile, nor let that profile reach other jobs.
        monkeypatch.setattr(
            sched, "_janus_home", None if module_hook == "unset" else root
        )

        # Same-named pre-run script in both homes, each saying which home it
        # was resolved from and which JANUS_HOME it was handed.
        for home, label in ((root, "root"), (profile_home, "support")):
            (home / "scripts").mkdir(parents=True, exist_ok=True)
            (home / "scripts" / "which_home.py").write_text(
                "import os\n"
                f"print({label!r} + ':' + os.environ.get('JANUS_HOME', ''))\n",
                encoding="utf-8",
            )

        profile_job = {"id": "prof", "name": "profile-job", "profile": "support"}
        default_job = {"id": "dflt", "name": "default-job", "profile": None}

        monkeypatch.setattr(sched, "get_due_jobs", lambda: [profile_job, default_job])
        monkeypatch.setattr(sched, "advance_next_run", lambda *_a, **_kw: None)
        monkeypatch.setattr(sched, "save_job_output", lambda _jid, _o: None)
        monkeypatch.setattr(sched, "mark_job_run", lambda *_a, **_kw: None)
        monkeypatch.setattr(sched, "_deliver_result", lambda *_a, **_kw: None)
        monkeypatch.setattr(
            "agent.outbound_webhooks.emit_cron_complete", lambda **_kw: None
        )

        # The two jobs meet through files: one runs in another process.
        sync = tmp_path / "sync"
        sync.mkdir()
        monkeypatch.setenv("JANUS_TEST_SYNC_DIR", str(sync))
        _use_fake_child(
            monkeypatch,
            tmp_path,
            "import time\n"
            "from pathlib import Path\n"
            "import cron.scheduler as sched\n"
            "SYNC = Path(os.environ['JANUS_TEST_SYNC_DIR'])\n"
            "def _impl(job):\n"
            "    ok, out = sched._run_job_script('which_home.py')\n"
            "    view = {\n"
            "        'home': str(sched._get_janus_home()),\n"
            "        'lock_file': str(sched._get_lock_paths()[1]),\n"
            "        'script': out.strip() if ok else 'FAILED: ' + out,\n"
            "    }\n"
            "    (SYNC / 'profile_view.json').write_text(json.dumps(view), encoding='utf-8')\n"
            "    (SYNC / 'profile_inside').touch()\n"
            "    deadline = time.monotonic() + 30\n"
            "    while not (SYNC / 'default_looked').exists() and time.monotonic() < deadline:\n"
            "        time.sleep(0.05)\n"
            "    return True, 'doc', 'ok', None\n"
            "sched._run_job_impl = _impl\n",
        )

        seen: dict = {}

        def fake_run_job_impl(job):
            # Only the default job gets here; the profile job is in its process.
            deadline = time.monotonic() + 30
            while not (sync / "profile_inside").exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            if (sync / "profile_inside").exists():
                ok, script_out = sched._run_job_script("which_home.py")
                seen["default"] = {
                    "job": job["id"],
                    "home": sched._get_janus_home(),
                    "lock_file": sched._get_lock_paths()[1],
                    "script": script_out.strip() if ok else f"FAILED: {script_out}",
                }
            (sync / "default_looked").touch()
            return True, "doc", "ok", None

        monkeypatch.setattr(sched, "_run_job_impl", fake_run_job_impl)

        sched.tick(verbose=False)

        assert "default" in seen, "default job never overlapped the profile job"
        assert seen["default"]["job"] == "dflt"

        # The concurrent default job keeps the scheduler's own home.
        assert seen["default"]["home"] == root
        assert seen["default"]["lock_file"] == root / "cron" / ".tick.lock"
        assert seen["default"]["script"] == f"root:{root}"

        # Guard: the profile job itself still runs under its profile.
        profile_view = json.loads((sync / "profile_view.json").read_text(encoding="utf-8"))
        assert profile_view["home"] == str(profile_home)
        assert profile_view["lock_file"] == str(profile_home / "cron" / ".tick.lock")
        assert profile_view["script"] == f"support:{profile_home}"

        # And nothing is left pointing at the profile afterwards.
        assert sched._get_janus_home() == root
        assert sched._get_lock_paths()[1] == root / "cron" / ".tick.lock"


# ---------------------------------------------------------------------------
# Profile jobs run in their own process
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Stand-in for the job process: cron/profile_job.py's real entry point, with
# whatever the test puts in __BODY__ swapped in first. ``_record(stage)``
# writes what the job sees from inside its own process to the file named by
# JANUS_TEST_CHILD_OBSERVED, which the child inherits from the scheduler.
_FAKE_CHILD = """
import json, os, sys
sys.path.insert(0, __REPO__)

def _record(stage):
    import cron.scheduler as sched
    from janus_constants import get_janus_home
    path = os.environ["JANUS_TEST_CHILD_OBSERVED"]
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        data = {}
    data[stage] = {
        "pid": os.getpid(),
        "env_home": os.environ.get("JANUS_HOME"),
        "only": os.environ.get("JANUS_PROFILE_TEST_ONLY"),
        "shared": os.environ.get("JANUS_PROFILE_TEST_SHARED"),
        "terminal_cwd": os.environ.get("TERMINAL_CWD"),
        "janus_home": str(get_janus_home()),
        "scheduler_home": str(sched._get_janus_home()),
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)

__BODY__

from cron.profile_job import run
run()
"""

# The agent and provider replaced inside the job process. Everything else in
# _run_job_impl is real, including the profile .env load.
_CHILD_AGENT_STUBS = """
import cron.scheduler as sched
from janus_cli import runtime_provider

class FakeAgent:
    def __init__(self, **kwargs):
        _record("init")

    def run_conversation(self, *_a, **_kw):
        _record("run")
        return {"final_response": "done", "messages": []}

    def get_activity_summary(self):
        return {"seconds_since_activity": 0.0}

    def close(self):
        pass

fake_mod = type(sys)("run_agent")
fake_mod.AIAgent = FakeAgent
sys.modules["run_agent"] = fake_mod
runtime_provider.resolve_runtime_provider = lambda **_kw: {
    "provider": "test",
    "api_key": "test-key",
    "base_url": "http://test.local",
    "api_mode": "chat_completions",
}
sched._build_job_prompt = lambda job, prerun_script=None: "hi"
sched._resolve_origin = lambda job: None
sched._resolve_delivery_target = lambda job: None
sched._resolve_cron_enabled_toolsets = lambda job, cfg: None
os.environ["JANUS_CRON_TIMEOUT"] = "0"
"""


def _use_fake_child(monkeypatch, tmp_path, body: str) -> Path:
    """Point the scheduler's job-process command at a fake child script.

    Returns the file the child writes its observations to.
    """
    import sys
    import cron.scheduler as sched

    script = tmp_path / "fake_child.py"
    script.write_text(
        _FAKE_CHILD.replace("__REPO__", repr(str(_REPO_ROOT))).replace("__BODY__", body),
        encoding="utf-8",
    )
    observed = tmp_path / "child_observed.json"
    monkeypatch.setenv("JANUS_TEST_CHILD_OBSERVED", str(observed))
    monkeypatch.setattr(
        sched, "_profile_job_argv", lambda: [sys.executable, str(script)], raising=False
    )
    return observed


def _read_observed(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


class TestProfileJobRunsInItsOwnProcess:
    """A profile job's .env, home and cwd stay inside a process of its own.

    The scheduler runs inside the gateway and the desktop backend, next to
    other cron jobs and live chats. os.environ is process-wide, so a profile's
    .env loaded there would be visible to all of them for the whole run.
    """

    def test_profile_env_stays_in_the_job_process(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        import cron.scheduler as sched

        root, profile_home = isolated_cron_profile_home
        (profile_home / ".env").write_text(
            "JANUS_PROFILE_TEST_ONLY=profile-only\n"
            "JANUS_PROFILE_TEST_SHARED=profile-value\n",
            encoding="utf-8",
        )
        here: dict = {}
        TestRunJobProfileContext._install_agent_stubs(monkeypatch, here)
        monkeypatch.setenv("JANUS_PROFILE_TEST_SHARED", "outer")
        monkeypatch.delenv("JANUS_PROFILE_TEST_ONLY", raising=False)
        observed = _use_fake_child(monkeypatch, tmp_path, _CHILD_AGENT_STUBS)

        job = {"id": "envjob", "name": "profile-env-job", "profile": "support"}
        success, _output, response, error = sched.run_job(job)

        assert success is True, error
        assert response == "done"
        assert "env_home_during_init" not in here, (
            "the profile job's agent ran inside the scheduler process"
        )
        child = _read_observed(observed)
        assert set(child) == {"init", "run"}, child
        for stage in ("init", "run"):
            seen = child[stage]
            assert seen["pid"] != os.getpid()
            assert seen["only"] == "profile-only"
            assert seen["shared"] == "profile-value"
            assert seen["env_home"] == str(profile_home.resolve())
            assert seen["janus_home"] == str(profile_home.resolve())
            assert seen["scheduler_home"] == str(profile_home.resolve())
        assert os.environ["JANUS_PROFILE_TEST_SHARED"] == "outer"
        assert "JANUS_PROFILE_TEST_ONLY" not in os.environ
        assert os.environ["JANUS_HOME"] == str(root)
        assert sched._get_janus_home() == root

    def test_job_process_reads_cron_storage_from_the_scheduler(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        """Outputs are saved by the scheduler under its own home, so the job's
        previous run and its context_from sources must be read from there,
        not from the profile's cron/ folder."""
        import cron.jobs as cron_jobs
        import cron.scheduler as sched

        root, profile_home = isolated_cron_profile_home
        cron_jobs.save_job_output("aaaaaaaaaaaa", "SOURCE JOB OUTPUT")
        cron_jobs.save_job_output("bbbbbbbbbbbb", "PREVIOUS RUN OUTPUT")
        # A stale copy in the profile's cron/ must not be what the job sees.
        stale = profile_home / "cron" / "output" / "bbbbbbbbbbbb"
        stale.mkdir(parents=True)
        (stale / "2020-01-01_00-00-00.md").write_text("PROFILE COPY", encoding="utf-8")

        TestRunJobProfileContext._install_agent_stubs(monkeypatch, {})
        observed = _use_fake_child(
            monkeypatch,
            tmp_path,
            "import cron.jobs\n"
            "import cron.scheduler as sched\n"
            "def _impl(job):\n"
            "    seen = {\n"
            "        'prompt': sched._build_job_prompt(job),\n"
            "        'jobs_file': str(cron.jobs._jobs_file()),\n"
            "    }\n"
            "    with open(os.environ['JANUS_TEST_CHILD_OBSERVED'], 'w', encoding='utf-8') as fh:\n"
            "        json.dump(seen, fh)\n"
            "    return True, 'doc', 'ok', None\n"
            "sched._run_job_impl = _impl\n",
        )

        job = {
            "id": "bbbbbbbbbbbb",
            "name": "chained",
            "prompt": "summarize",
            "profile": "support",
            "context_from": "aaaaaaaaaaaa",
        }
        success, _output, _response, error = sched.run_job(job)

        assert success is True, error
        seen = _read_observed(observed)
        assert "SOURCE JOB OUTPUT" in seen["prompt"]
        assert "PREVIOUS RUN OUTPUT" in seen["prompt"]
        assert "PROFILE COPY" not in seen["prompt"]
        # The agent's own cronjob tool lists and edits the scheduler's jobs too.
        assert seen["jobs_file"] == str(root / "cron" / "jobs.json")

    def test_workdir_applies_in_the_job_process_only(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        import cron.scheduler as sched

        root, profile_home = isolated_cron_profile_home
        workdir = root / "myproject"
        workdir.mkdir()
        here: dict = {}
        TestRunJobProfileContext._install_agent_stubs(monkeypatch, here)
        monkeypatch.delenv("TERMINAL_CWD", raising=False)
        observed = _use_fake_child(monkeypatch, tmp_path, _CHILD_AGENT_STUBS)

        job = {
            "id": "combo",
            "name": "combo-job",
            "profile": "support",
            "workdir": str(workdir),
        }
        success, _output, _response, error = sched.run_job(job)

        assert success is True, error
        assert "env_home_during_init" not in here
        child = _read_observed(observed)
        assert child["run"]["terminal_cwd"] == str(workdir)
        assert child["run"]["janus_home"] == str(profile_home.resolve())
        assert "TERMINAL_CWD" not in os.environ

    def test_exception_in_the_job_process_is_raised_here(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        """Same contract as an in-process job: tick() marks it failed and
        delivers nothing, instead of delivering an error document."""
        import cron.scheduler as sched

        TestRunJobProfileContext._install_agent_stubs(monkeypatch, {})
        _use_fake_child(
            monkeypatch,
            tmp_path,
            "import cron.scheduler as sched\n"
            "def _boom(job):\n"
            "    raise ValueError('boom')\n"
            "sched._run_job_impl = _boom\n",
        )

        job = {"id": "raises", "name": "raises", "profile": "support"}
        with pytest.raises(RuntimeError, match="ValueError: boom"):
            sched.run_job(job)

    def test_job_process_that_dies_without_a_result_fails_the_job(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        import cron.scheduler as sched

        TestRunJobProfileContext._install_agent_stubs(monkeypatch, {})
        _use_fake_child(
            monkeypatch,
            tmp_path,
            "print('kaboom: the import failed')\nsys.exit(3)\n",
        )

        job = {"id": "dies", "name": "dies", "profile": "support"}
        with pytest.raises(RuntimeError) as excinfo:
            sched.run_job(job)

        message = str(excinfo.value)
        assert "3" in message
        assert "kaboom: the import failed" in message

    def test_job_process_exits_even_if_a_worker_thread_hangs(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        """In-process, a tool call stuck past the inactivity timeout just
        leaks a thread. A job process must not stay alive for it: it would
        linger for good, one more for every run of the job."""
        import time
        import cron.scheduler as sched
        from gateway.status import _pid_exists

        TestRunJobProfileContext._install_agent_stubs(monkeypatch, {})
        observed = _use_fake_child(
            monkeypatch,
            tmp_path,
            "import threading, time\n"
            "import cron.scheduler as sched\n"
            "import cron.profile_job\n"
            "cron.profile_job.EXIT_GRACE_SECONDS = 0.5\n"
            "def _impl(job):\n"
            "    threading.Thread(target=time.sleep, args=(30,)).start()\n"
            "    _record('run')\n"
            "    return True, 'doc', 'finished', None\n"
            "sched._run_job_impl = _impl\n",
        )

        job = {"id": "hangs", "name": "hangs", "profile": "support"}
        success, _output, response, error = sched.run_job(job)

        assert (success, response, error) == (True, "finished", None)
        pid = _read_observed(observed)["run"]["pid"]
        deadline = time.monotonic() + 20
        while _pid_exists(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _pid_exists(pid), "the job process lived on"

    def test_profile_that_is_the_scheduler_home_runs_in_process(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        """Pinning the scheduler's own profile needs no second process."""
        import cron.scheduler as sched

        root, _profile_home = isolated_cron_profile_home
        here: dict = {}
        TestRunJobProfileContext._install_agent_stubs(monkeypatch, here)
        observed = _use_fake_child(monkeypatch, tmp_path, _CHILD_AGENT_STUBS)

        job = {"id": "dflt", "name": "default-pinned", "profile": "default"}
        success, *_ = sched.run_job(job)

        assert success is True
        assert here["janus_home_during_init"] == str(root)
        assert _read_observed(observed) == {}


# ---------------------------------------------------------------------------
# Workdir jobs run in their own process
# ---------------------------------------------------------------------------

# Holds the job's run, wherever it happens, until the test has looked around:
# the job creates the file named by JANUS_TEST_JOB_RUNNING, then waits for the
# one named by JANUS_TEST_JOB_RELEASE.
_HOLD_THE_RUN = """
def _hold_the_run():
    import os, pathlib, time
    pathlib.Path(os.environ["JANUS_TEST_JOB_RUNNING"]).touch()
    release = pathlib.Path(os.environ["JANUS_TEST_JOB_RELEASE"])
    deadline = time.monotonic() + 30
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
"""

_CHILD_AGENT_HOLDS_THE_RUN = _CHILD_AGENT_STUBS + _HOLD_THE_RUN + """
_unheld_run = FakeAgent.run_conversation

def _held_run(self, *a, **kw):
    _hold_the_run()
    return _unheld_run(self, *a, **kw)

FakeAgent.run_conversation = _held_run
"""


class TestWorkdirJobRunsInItsOwnProcess:
    """An agent workdir job's working directory stays inside a process of its own.

    The job's agent works in its workdir through TERMINAL_CWD, which is
    process-wide, and the scheduler runs inside the gateway and the desktop
    backend, next to other cron jobs and live chats: pointed at the workdir
    here, their terminal and file tools would work in the job's project for
    as long as it runs. A no_agent job's workdir is only the cwd its script
    process starts in, so it runs here, and must not move this process's cwd.
    """

    @staticmethod
    def _hold_runs(monkeypatch, tmp_path) -> tuple[Path, Path]:
        running = tmp_path / "job-running"
        release = tmp_path / "job-release"
        monkeypatch.setenv("JANUS_TEST_JOB_RUNNING", str(running))
        monkeypatch.setenv("JANUS_TEST_JOB_RELEASE", str(release))
        return running, release

    @staticmethod
    def _while_running(job: dict, running: Path, release: Path, look):
        """Run *job*, call *look()* while it runs, and return both results."""
        import threading
        import time
        import cron.scheduler as sched

        results: list = []
        runner = threading.Thread(target=lambda: results.append(sched.run_job(job)))
        runner.start()
        try:
            deadline = time.monotonic() + 25
            while not running.exists() and runner.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert running.exists(), f"the job never started: {results}"
            seen = look()
        finally:
            release.touch()
            runner.join(timeout=30)
        assert results, "the job did not finish"
        return results[0], seen

    def test_this_process_keeps_its_terminal_cwd_while_a_workdir_job_runs(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        import sys

        root, _profile_home = isolated_cron_profile_home
        workdir = root / "myproject"
        workdir.mkdir()
        monkeypatch.setenv("TERMINAL_CWD", str(root))
        running, release = self._hold_runs(monkeypatch, tmp_path)
        here: dict = {}
        TestRunJobProfileContext._install_agent_stubs(monkeypatch, here)
        in_process_agent = sys.modules["run_agent"].AIAgent
        hold_ns: dict = {}
        exec(_HOLD_THE_RUN, hold_ns)
        unheld_run = in_process_agent.run_conversation

        def held_run(self, *a, **kw):
            hold_ns["_hold_the_run"]()
            return unheld_run(self, *a, **kw)

        monkeypatch.setattr(in_process_agent, "run_conversation", held_run)
        observed = _use_fake_child(monkeypatch, tmp_path, _CHILD_AGENT_HOLDS_THE_RUN)

        job = {"id": "wdjob", "name": "workdir-job", "workdir": str(workdir)}
        (success, _output, response, error), seen = self._while_running(
            job, running, release, lambda: os.environ.get("TERMINAL_CWD")
        )

        assert seen == str(root)
        assert (success, response, error) == (True, "done", None)
        # The job itself still works in its workdir, under the scheduler's home.
        child = _read_observed(observed)
        assert child["run"]["terminal_cwd"] == str(workdir)
        assert child["run"]["scheduler_home"] == str(root)
        assert os.environ["TERMINAL_CWD"] == str(root)

    def test_a_no_agent_workdir_job_runs_here_and_keeps_this_process_cwd(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        import cron.scheduler as sched

        root, _profile_home = isolated_cron_profile_home
        workdir = root / "myproject"
        workdir.mkdir()
        scripts = root / "scripts"
        scripts.mkdir()
        (scripts / "where.py").write_text(
            _HOLD_THE_RUN + "\n_hold_the_run()\nprint('done')\n",
            encoding="utf-8",
        )
        running, release = self._hold_runs(monkeypatch, tmp_path)
        monkeypatch.setattr("cron.scheduler._janus_home", None)
        monkeypatch.setattr(
            sched,
            "_run_job_in_own_process",
            lambda job, _home: (False, "", "", "started a job process"),
        )
        cwd_before = os.getcwd()

        job = {
            "id": "najob",
            "name": "no-agent-workdir-job",
            "no_agent": True,
            "script": "where.py",
            "workdir": str(workdir),
        }
        (success, output, _response, error), seen = self._while_running(
            job, running, release, os.getcwd
        )

        assert seen == cwd_before
        assert success is True, error
        assert output.strip().endswith("done"), output
        assert os.getcwd() == cwd_before

    def test_a_no_agent_job_pinned_to_another_profile_still_gets_its_own_process(
        self, isolated_cron_profile_home, monkeypatch
    ):
        """Its script runs under the profile's home and .env, which must not
        be loaded here, so its workdir doesn't keep it in this process."""
        import cron.scheduler as sched

        root, profile_home = isolated_cron_profile_home
        workdir = root / "myproject"
        workdir.mkdir()
        monkeypatch.setattr(sched, "_janus_home", None)
        job_processes: list = []

        def record_job_process(job, home):
            job_processes.append((job["id"], Path(home).resolve()))
            return True, "doc", "ok", None

        monkeypatch.setattr(sched, "_run_job_in_own_process", record_job_process)
        job = {
            "id": "naprof",
            "name": "no-agent-profile-job",
            "no_agent": True,
            "script": "where.py",
            "workdir": str(workdir),
            "profile": "support",
        }

        assert sched.run_job(job) == (True, "doc", "ok", None)
        assert job_processes == [("naprof", profile_home.resolve())]

    def test_background_delegations_outlive_the_job_in_its_process(
        self, isolated_cron_profile_home, monkeypatch, tmp_path
    ):
        """A job's background delegations keep running after the job returns,
        as they do in the gateway. They run on daemon threads, so the job
        process stays up until they finish; the scheduler takes the job's
        result without waiting for them."""
        import time
        import cron.scheduler as sched

        root, _profile_home = isolated_cron_profile_home
        workdir = root / "myproject"
        workdir.mkdir()
        running, release = self._hold_runs(monkeypatch, tmp_path)
        TestRunJobProfileContext._install_agent_stubs(monkeypatch, {})
        observed = _use_fake_child(
            monkeypatch,
            tmp_path,
            _HOLD_THE_RUN
            + "import cron.scheduler as sched\n"
            "from types import SimpleNamespace\n"
            "def _delegated_work():\n"
            "    _hold_the_run()\n"
            "    _record('delegation_done')\n"
            "    return {'status': 'completed', 'summary': 'done'}\n"
            "def _impl(job):\n"
            "    from agent.background_delegation import get_manager\n"
            "    get_manager().start(\n"
            "        child=SimpleNamespace(session_id='child'), goal='work',\n"
            "        parent_agent=SimpleNamespace(session_id='parent'),\n"
            "        run_child=_delegated_work,\n"
            "    )\n"
            "    return True, 'doc', 'ok', None\n"
            "sched._run_job_impl = _impl\n",
        )

        job = {"id": "bgjob", "name": "background-job", "workdir": str(workdir)}
        started = time.monotonic()
        success, _output, response, error = sched.run_job(job)
        returned_after = time.monotonic() - started

        assert (success, response, error) == (True, "ok", None)
        # The delegation cannot finish before the release below (or 30 s).
        assert returned_after < 20, f"run_job waited {returned_after:.0f}s"
        release.touch()
        deadline = time.monotonic() + 20
        while "delegation_done" not in _read_observed(observed) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert "delegation_done" in _read_observed(observed), (
            "the job process ended before its background delegation finished"
        )
