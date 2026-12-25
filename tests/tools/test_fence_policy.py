"""terminal.sandbox settings become an immutable policy, or a refusal."""
import ast
import os
from pathlib import Path

import pytest

from tools.environments.fence import FenceError, FencePolicy, JobRef, entry_state, policy_from_config

_REPO = Path(__file__).resolve().parents[2]


def cfg(**s):
    return {"terminal": {"sandbox": s}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake user home with the Janus home inside it."""
    user = tmp_path / "user"
    (user / ".janus" / "scripts").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("JANUS_HOME", str(user / ".janus"))
    return user


@pytest.mark.parametrize("config", [
    None, {}, {"terminal": None}, cfg(), cfg(mode="off"), cfg(mode=False), cfg(mode=None),
    cfg(mode="off", write_roots="junk", jobs={"a": {}}),
])
def test_off_gives_no_policy(config):
    assert policy_from_config(config, unattended=True) is None


def test_unattended_scope_leaves_people_alone(home):
    assert policy_from_config(cfg(mode="enforce"), unattended=False) is None
    assert policy_from_config(cfg(mode="enforce"), unattended=True) is not None
    assert policy_from_config(cfg(mode="enforce", scope="all"), unattended=False) is not None


@pytest.mark.parametrize("bad, name", [
    ({"mode": "enforced"}, "mode"),
    ({"mode": True}, "mode"),
    ({"mode": "report"}, "not available"),
    ({"mode": "enforce", "scope": "cron"}, "scope"),
    ({"mode": "enforce", "jobs": ["a"]}, "jobs"),
    ({"mode": "enforce", "write_roots": "~/Work"}, "write_roots"),
    ({"mode": "enforce", "write_roots": ["relative/dir"]}, "write_roots"),
    ({"mode": "enforce", "write_roots": [None]}, "write_roots"),
    ({"mode": "enforce", "read_deny": ["relative"]}, "read_deny"),
    ({"mode": "enforce", "apple_events": ['com.apple.x") (allow default']}, "apple_events"),
    ({"mode": "enforce", "write_root": ["/x"]}, "write_root"),
])
def test_doubtful_settings_are_refused(home, bad, name):
    with pytest.raises(FenceError, match=name):
        policy_from_config(cfg(**bad), unattended=True)


@pytest.mark.parametrize("value", ["enforce", [], 1])
def test_section_of_the_wrong_type_is_refused(value):
    with pytest.raises(FenceError, match="terminal.sandbox"):
        policy_from_config({"terminal": {"sandbox": value}}, unattended=True)


@pytest.mark.parametrize("entry", ["/", "~", "~/..", "~/.janus", "~/.janus/scripts"])
def test_dangerous_write_roots_are_refused(home, entry):
    with pytest.raises(FenceError, match="write_roots"):
        policy_from_config(cfg(mode="enforce", write_roots=[entry]), unattended=True)


def test_symlinked_and_missing_roots(home, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    policy = policy_from_config(
        cfg(mode="enforce", write_roots=[str(link), "~/later"]), unattended=True)
    assert policy.write_roots == (os.path.realpath(real), os.path.realpath(home / "later"))


def test_symlink_into_the_janus_home_is_refused(home, tmp_path):
    link = tmp_path / "innocent"
    link.symlink_to(home / ".janus" / "scripts")
    with pytest.raises(FenceError, match="write_roots"):
        policy_from_config(cfg(mode="enforce", write_roots=[str(link)]), unattended=True)


def test_start_folder_only_for_people(home):
    work = home / "work"
    work.mkdir()
    config = cfg(mode="enforce", scope="all")
    person = policy_from_config(config, unattended=False, start_dir=str(work))
    robot = policy_from_config(config, unattended=True, start_dir=str(work))
    assert os.path.realpath(work) in person.write_roots
    assert robot.write_roots == ()


@pytest.mark.parametrize("start", ["/", "~", "~/.janus", "~/.janus/scripts"])
def test_wide_start_folder_is_left_out(home, start):
    policy = policy_from_config(
        cfg(mode="enforce", scope="all"), unattended=False, start_dir=os.path.expanduser(start))
    assert policy.write_roots == ()


def test_profile_closes_both_homes(home, monkeypatch):
    profile = home / ".janus" / "profiles" / "p"
    profile.mkdir(parents=True)
    monkeypatch.setenv("JANUS_HOME", str(profile))
    policy = policy_from_config(cfg(mode="enforce"), unattended=True)
    assert set(policy.janus_homes) == {
        os.path.realpath(profile), os.path.realpath(home / ".janus")}


def test_json_round_trip_and_key(home):
    policy = policy_from_config(
        cfg(mode="enforce", write_roots=["~/a"], read_deny=["~/b"],
            apple_events=["com.apple.reminders"]), unattended=True)
    back = FencePolicy.from_json(policy.to_json())
    assert back == policy and back.key == policy.key
    wider = policy.with_folders(["/x/work"], ["/x/work/.git"])
    assert wider.key != policy.key
    assert wider.own_folders == ("/x/work",) and wider.git_dirs == ("/x/work/.git",)


@pytest.mark.parametrize("raw", ["{", "[]", "{}", '{"write_roots": "abc"}', "null"])
def test_unreadable_policy_is_refused(raw):
    with pytest.raises(FenceError):
        FencePolicy.from_json(raw)


def test_sandbox_declared_identically_in_both_loaders():
    from janus_cli.config import DEFAULT_CONFIG

    declared = DEFAULT_CONFIG["terminal"]["sandbox"]
    assert declared["mode"] == "off"
    found = [
        ast.literal_eval(value)
        for node in ast.walk(ast.parse((_REPO / "cli.py").read_text(encoding="utf-8")))
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values)
        if isinstance(key, ast.Constant) and key.value == "sandbox"
    ]
    assert found == [declared]


# ── settings for one job ─────────────────────────────────────────────────

A = JobRef("a", "f1")


def for_job(entry, job=A, **general):
    general.setdefault("mode", "enforce")
    general = {"write_roots": ["/w/x"], "apple_events": ["com.x"], **general}
    return policy_from_config(cfg(**general, jobs={"a": entry}), unattended=True, job=job)


def test_approved_entry_adds_to_the_general_lists():
    policy = for_job({"write_roots": ["/w/a"], "apple_events": ["com.a"], "approved": "f1"})
    assert policy.write_roots == ("/w/x", "/w/a") and policy.apple_events == ("com.x", "com.a")


@pytest.mark.parametrize("off", ["off", False])  # YAML reads a bare off as False
def test_approved_off_gives_no_policy(off):
    assert for_job({"mode": off, "approved": "f1"}) is None


@pytest.mark.parametrize("job", [JobRef("b", "f1"), None])
def test_an_entry_is_for_its_own_job(job):
    assert for_job({"mode": "off", "write_roots": ["/w/a"], "approved": "f1"}, job) == for_job({}, job)


@pytest.mark.parametrize("approved, now", [("f1", "f2"), ("f1", None), (None, "f1"), (None, None)])
def test_lapsed_entry_opens_nothing(approved, now):
    entry = {"mode": "off", "write_roots": ["/w/a"], "apple_events": ["com.a"]}
    if approved:
        entry["approved"] = approved
    assert for_job(entry, JobRef("a", now)) == for_job({})


@pytest.mark.parametrize("now", ["f1", "f2", None])
@pytest.mark.parametrize("general", ["off", False, None])
def test_enforce_in_an_entry_always_counts(now, general):
    """Else an agent could leave the sandbox by changing its own job."""
    policy = for_job({"mode": "enforce", "write_roots": ["/w/a"], "approved": "f1"},
                     JobRef("a", now), mode=general)
    assert policy.write_roots == (("/w/x", "/w/a") if now == "f1" else ("/w/x",))
    assert for_job({"mode": "enforce", "approved": "f1"}, JobRef("b", "f1"), mode=general) is None


@pytest.mark.parametrize("bad", [
    {"mode": "report"}, {"mode": "of"}, {"mode": True}, {"roots": []}, {"write_roots": ["~"]},
    {"write_roots": "/w/a"}, {"apple_events": ["x y"]}, {"approved": 3}, "off", None])
@pytest.mark.parametrize("job", [A, JobRef("b", "f1"), None])
@pytest.mark.parametrize("general", ["enforce", "off"])
def test_a_bad_entry_refuses_every_run(bad, job, general):
    with pytest.raises(FenceError, match=r"terminal\.sandbox\.jobs\.a"):
        for_job(bad, job, mode=general)


@pytest.mark.parametrize("jobs", [["a"], "a"])
def test_jobs_must_be_a_group(jobs):
    with pytest.raises(FenceError, match=r"terminal\.sandbox\.jobs"):
        policy_from_config(cfg(mode="off", jobs=jobs), unattended=True)


def test_state_of_an_entry():
    config = cfg(jobs={"a": {"approved": "f1"}})
    assert entry_state(config, A) == "approved"
    assert entry_state(config, JobRef("a", "f2")) == entry_state(config, JobRef("a", None)) == "lapsed"
    assert entry_state(config, JobRef("b", "f1")) is entry_state({}, A) is None
