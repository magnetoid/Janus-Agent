"""``mode: report``: nothing is blocked, and what ``enforce`` would block is recorded."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

from tools.environments import fence, fence_macos, fence_report
from tools.environments.fence import FenceError, FencePolicy, JobRef, policy_from_config

needs_macos_fence = pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists(fence_macos.SANDBOX_EXEC),
    reason="needs the macOS sandbox")
TAG = "janus-run-0123456789abcdef"
ENFORCE = FencePolicy(write_roots=("/w/a",), janus_homes=("/h",))
REPORT = FencePolicy(write_roots=("/w/b",), janus_homes=("/h",), report=TAG)


def cfg(**section):
    return {"terminal": {"sandbox": section}}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("JANUS_TERMINAL_SANDBOX", raising=False)
    monkeypatch.setattr(fence, "_started", set())
    monkeypatch.setattr(fence_report, "_finished", set())
    monkeypatch.setattr(fence_report, "_followers", {})
    monkeypatch.setattr(fence_report, "_held", {})


@pytest.fixture
def on_macos(monkeypatch, tmp_path):
    """A stand-in for sandbox-exec; returns what was followed."""
    followed = []
    tool = tmp_path / "sandbox-exec"
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr(fence.sys, "platform", "darwin")
    monkeypatch.setattr(fence_macos, "SANDBOX_EXEC", str(tool))
    monkeypatch.setattr(fence_report, "follow", followed.append)
    return tool, followed


# ── policy ───────────────────────────────────────────────────────────────


def test_report_survives_the_way_to_another_process():
    assert FencePolicy.from_json(REPORT.to_json()) == REPORT
    assert "report" not in json.loads(ENFORCE.to_json())


@pytest.mark.parametrize("bad", ['x") (allow default', "janus-run-", ["a"], 1])
def test_a_forged_tag_is_refused(bad):
    """It is pasted into the profile."""
    raw = {**json.loads(ENFORCE.to_json()), "report": bad}
    with pytest.raises(FenceError):
        FencePolicy.from_json(json.dumps(raw))


def test_every_unattended_run_has_its_own_tag():
    tags = {FencePolicy.from_json(fence.unattended_value(cfg(mode="report"))).report for _ in range(3)}
    assert len(tags) == 3 and "" not in tags


def test_commands_of_one_chat_share_a_shell():
    config = cfg(mode="report", scope="all")
    first, second = (policy_from_config(config, unattended=False) for _ in range(2))
    assert first.report and first.key == second.key


def test_a_child_process_keeps_the_tag_of_its_run(monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", REPORT.to_json())
    assert FencePolicy.from_json(fence.unattended_value(cfg(mode="report"))).report == TAG
    assert FencePolicy.from_json(fence.unattended_value(cfg(mode="off"))).report == TAG


@pytest.mark.parametrize("one, other", [(ENFORCE, REPORT), (REPORT, ENFORCE)])
def test_enforce_wins_over_report_and_is_not_narrowed_by_it(one, other):
    both = one.stricter(other)
    assert both.report == "" and both.write_roots == ("/w/a",)


@pytest.mark.parametrize("general, fingerprint, expected", [
    ("off", "f1", "report"), ("off", "f2", "report"), ("enforce", "f1", "report"), ("enforce", "f2", "enforce")])
def test_a_changed_job_cannot_leave_enforce_through_report(general, fingerprint, expected):
    policy = policy_from_config(
        cfg(mode=general, jobs={"a": {"mode": "report", "approved": "f1"}}),
        unattended=True, job=JobRef("a", fingerprint))
    assert ("report" if policy.report else "enforce") == expected


def test_no_hint_about_a_sandbox_that_blocks_nothing():
    assert fence.blocked_hint(ENFORCE, "Operation not permitted", 1)
    assert fence.blocked_hint(REPORT, "Operation not permitted", 1) is None


# ── profile ──────────────────────────────────────────────────────────────


def test_every_closing_rule_only_records():
    from dataclasses import replace

    policy = FencePolicy(write_roots=("/w/a",), own_folders=("/w/own",), git_dirs=("/w/g",),
                         read_deny=("/w/d",), apple_events=("com.a",), janus_homes=("/h",))
    closed, _ = fence_macos.build(policy, "/p")
    recording, _ = fence_macos.build(replace(policy, report=TAG), "/p")
    record = f'(allow (with report) (with message "{TAG}") '
    assert "(deny " not in recording
    assert recording.count(record) == closed.count("(deny ") + 1  # and programs that need to be outside


def test_a_fence_that_cannot_start_lets_the_command_run(on_macos):
    tool, followed = on_macos
    tool.write_text("#!/bin/sh\necho rejected >&2\nexit 65\n", encoding="utf-8")
    assert fence.fenced_argv(["/bin/echo", "x"], REPORT, "/p") == ["/bin/echo", "x"]
    (run,) = fence_report.runs()
    assert run["tag"] == TAG and "rejected" in run["gaps"][0] and not followed
    with pytest.raises(FenceError):
        fence.fenced_argv(["/bin/echo", "x"], ENFORCE, "/p")


def test_a_started_fence_is_followed(on_macos):
    argv = fence.fenced_argv(["/bin/echo", "x"], REPORT, "/p")
    assert argv[0] == str(on_macos[0]) and on_macos[1] == [TAG]
    fence.fenced_argv(["/bin/echo", "x"], ENFORCE, "/p")
    assert on_macos[1] == [TAG]


def test_report_is_refused_where_nothing_can_be_recorded(monkeypatch):
    monkeypatch.setattr(fence.sys, "platform", "linux")
    with pytest.raises(FenceError, match="macOS"):
        fence.fenced_argv(["x"], REPORT, "/p")


def test_a_full_disk_does_not_stop_the_command(on_macos, monkeypatch):
    def fail(_tag):
        raise OSError("no space")

    monkeypatch.setattr(fence_report, "follow", fail)
    assert fence.fenced_argv(["/bin/echo", "x"], REPORT, "/p")[-2:] == ["/bin/echo", "x"]


# ── records ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("message, expected", [
    (f"Sandbox: sh(12) allow file-write-create /w/a b (x)\n{TAG}", ("write", "/w/a b (x)", 1)),
    (f"Sandbox: my tool (beta)(12) allow file-write-unlink /w/two\nlines\n{TAG}", ("write", "/w/two\nlines", 1)),
    (f"3 duplicate reports for Sandbox: sh(12) allow file-read-data /h/.env\n{TAG}", ("read", "/h/.env", 3)),
    (f"Sandbox: x(1) allow appleevent-send com.apple.finder\n{TAG}", ("app", "com.apple.finder", 1)),
    (f"Sandbox: x(1) allow process-exec* /usr/bin/sudo\n{TAG}", ("program", "/usr/bin/sudo", 1)),
    (f"Sandbox: x(1) allow lsopen\n{TAG}", ("other", "lsopen", 1)),
    (f"Sandbox: sh(12) allow file-write-data /dev/null\n{TAG}-check", None),
    (f"Sandbox: sh(12) allow file-write-create /w/{TAG}\njanus-run-ffffffffffffffff", None),
    ("something else", None),
])
def test_reading_one_record(message, expected):
    assert fence_report.parse(message, TAG) == expected


def test_old_runs_are_removed_and_new_ones_stay():
    fence_report.begin(TAG, "old")
    path = fence_report.folder() / f"{TAG}.json"
    past = time.time() - (fence_report.KEEP_DAYS + 1) * 86400
    os.utime(path, (past, past))
    fence_report.begin("janus-run-ffffffffffffffff", "new")
    assert [p.name for p in fence_report.folder().glob("*.json")] == ["janus-run-ffffffffffffffff.json"]


def test_a_run_without_commands_is_not_listed():
    fence_report.begin(TAG, "job")
    fence_report.finish(TAG)
    assert fence_report.runs() == []


def test_a_follower_that_died_leaves_a_gap():
    fence_report.begin(TAG, "job")
    path = fence_report.folder() / f"{TAG}.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")),
                                "state": "open", "follower": 2 ** 22 + 1}), encoding="utf-8")
    (run,) = fence_report.runs()
    assert run["gaps"]


def test_a_replaced_follower_leaves_a_gap(monkeypatch):
    """What happened between the two was not read, also when the second one ends well."""
    fence_report.begin(TAG, "job")
    path = fence_report.folder() / f"{TAG}.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")),
                                "state": "open", "follower": 2 ** 22 + 1}), encoding="utf-8")
    lock = path.with_suffix(".lock")
    lock.touch()
    os.utime(lock, (1, 1))
    monkeypatch.setattr(fence_report.subprocess, "Popen",
                        lambda *_a, **_k: path.with_suffix(".ready").touch())
    fence_report.follow(TAG)
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "state": "done"}), encoding="utf-8")
    (run,) = fence_report.runs()
    assert run["gaps"]


def test_a_profile_sees_only_its_own_runs(monkeypatch, tmp_path):
    fence_report.begin(TAG, "chat")
    fence_report.gap(TAG, "x")
    assert len(fence_report.runs()) == 1
    place = fence_report.folder()
    monkeypatch.setattr(fence_report, "folder", lambda: place)
    monkeypatch.setenv("JANUS_HOME", str(tmp_path / "other"))
    assert fence_report.runs() == []


def test_recording_goes_on_until_the_background_work_is_done():
    value = REPORT.to_json()
    fence.name_run(value, "job")
    lock = fence_report.folder() / f"{TAG}.lock"
    lock.touch()
    first, second = fence.hold_run(value), fence.hold_run(value)
    fence.end_run(value)
    first()
    first()
    assert not lock.with_suffix(".end").exists()
    second()
    assert lock.with_suffix(".end").exists()


@pytest.mark.parametrize("mode, calls", [("report", ["begin", "body", "finish"]), ("enforce", ["body"])])
def test_a_cron_job_is_recorded_under_its_id(monkeypatch, mode, calls):
    from cron import scheduler
    from cron.jobs import cron_storage_home

    seen, tags = [], set()

    def begin(tag, label, home):
        assert label == "j1" and home == str(cron_storage_home())
        seen.append("begin")
        tags.add(tag)

    def finish(tag):
        seen.append("finish")
        tags.add(tag)

    def body(_job):
        seen.append("body")
        tags.add(fence.host_policy().report)
        raise RuntimeError("the job failed")

    monkeypatch.setattr("janus_cli.config.load_config", lambda: cfg(mode=mode))
    monkeypatch.setattr(fence_report, "begin", begin)
    monkeypatch.setattr(fence_report, "finish", finish)
    monkeypatch.setattr(scheduler, "_run_job_body", body)
    with pytest.raises(RuntimeError):
        scheduler._run_job_impl({"id": "j1"})
    assert seen == calls and len(tags) == 1


# ── real ─────────────────────────────────────────────────────────────────


@pytest.fixture
def base(monkeypatch):
    path = os.path.realpath(tempfile.mkdtemp(prefix="fr-", dir="/tmp"))
    monkeypatch.setattr(fence_macos, "temp_dirs", lambda: [])
    for name in ("open", "closed", "home", "janus-fence-me"):
        os.mkdir(f"{path}/{name}")
    with open(f"{path}/home/.env", "w", encoding="utf-8") as handle:
        handle.write("secret")
    yield path
    shutil.rmtree(path, ignore_errors=True)


@needs_macos_fence
@pytest.mark.timeout(90)
def test_a_real_run_is_recorded_and_not_stopped(base):
    policy = FencePolicy(write_roots=(f"{base}/open",), janus_homes=(f"{base}/home",), report=TAG)
    fence_report.begin(TAG, "job")
    command = (f"echo a > {base}/open/a; echo b > {base}/closed/b; cat {base}/home/.env; "
               "/usr/bin/sandbox-exec -p '(version 1)(allow default)' /bin/echo nested; "
               "/bin/launchctl print gui/$(id -u) > /dev/null && echo launchd; "
               "/usr/bin/crontab -l > /dev/null 2>&1; :")
    done = subprocess.run(fence.fenced_argv(["/bin/sh", "-c", command], policy, f"{base}/janus-fence-me"),
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and "secret" in done.stdout and "nested" in done.stdout
    assert "launchd" in done.stdout
    assert os.path.exists(f"{base}/closed/b")
    fence_report.finish(TAG)
    run = {}
    for _ in range(300):
        run = next(iter(fence_report.runs()), {})
        if run.get("state") == "done":
            break
        time.sleep(0.1)
    assert run.get("state") == "done", run
    if run["gaps"]:
        pytest.skip(f"this account cannot read the system log: {run['gaps']}")
    assert run["label"] == "job"
    assert run["findings"]["write"] == {f"{base}/closed/b": 1}
    assert f"{base}/home/.env" in run["findings"]["read"]
    assert {"/usr/bin/sandbox-exec", "/bin/launchctl", "/usr/bin/crontab"} <= set(run["findings"]["program"])
    left = {p.suffix for p in fence_report.folder().iterdir()}
    assert left == {".json"}
