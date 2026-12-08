"""Janus fixing a bug of its own: what the harness accepts, and what it leaves behind."""
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import contribute as c

BUG = c.Finding("described:add", "add() subtracts", "it does")
TEST = "tests/test_add.py"


def _sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "janus-src"
    (root / "tests").mkdir(parents=True)
    (root / "tools").mkdir()
    (root / "tools" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (root / "tests" / "test_old.py").write_text("def test_old():\n    assert True\n", encoding="utf-8")
    (root / "agent").mkdir()
    (root / "agent" / "evals.py").write_text("", encoding="utf-8")
    _sh(root, "init", "-q", "-b", "main")
    _sh(root, "config", "user.email", "t@example.com")
    _sh(root, "config", "user.name", "t")
    _sh(root, "add", "-A")
    _sh(root, "commit", "-qm", "base")
    return root


@pytest.fixture
def on(monkeypatch):
    settings = {"enabled": True, "max_cost_usd": 5.0}
    monkeypatch.setattr(c, "_config", lambda: settings)
    return settings


def _write(path, text):
    def do(tree):
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text(text, encoding="utf-8")
    return do


GOOD_TEST = _write(TEST, "from tools.calc import add\ndef test_add():\n    assert add(1, 2) == 3\n")
GOOD_FIX = _write("tools/calc.py", "def add(a, b):\n    return a + b\n")


def _tests_pass_when_fixed(tree, tests):
    """Stands in for the test runner: the bug is fixed or it isn't."""
    fixed = "a + b" in (tree / "tools" / "calc.py").read_text(encoding="utf-8")
    return (0, "") if fixed else (1, "\n".join(f"FAILED {test}::test_x" for test in tests))


def _run(repo, *steps, run_tests=_tests_pass_when_fixed, cost=0.5, prompts=None):
    todo = list(steps)

    def attempt(prompt, tree, *, max_cost_usd):
        if prompts is not None:
            prompts.append((prompt, max_cost_usd))
        for step in [todo.pop(0)] if todo else []:
            step(tree)
        return {"final_response": "It was the sign. cc @someone", "estimated_cost_usd": cost, "model": "m"}

    return c.contribute(BUG, repo=repo, attempt=attempt, run_tests=run_tests)


def _left_behind(repo):
    return _sh(repo, "branch", "--list", "janus-contribute/*").strip(), _sh(repo, "worktree", "list").strip().count("\n")


def test_a_good_run_leaves_a_branch_and_a_text(repo, on):
    main = _sh(repo, "rev-parse", "main")
    made = _run(repo, GOOD_TEST, GOOD_FIX)
    log = _sh(repo, "log", "--format=%s", f"main..{made['branch']}").split("\n")
    assert log[:2] == ["fix: add() subtracts", "test: add() subtracts"]
    assert all("Janus-Contribution:" in b for b in _sh(repo, "log", "--format=%B%x00", f"main..{made['branch']}").split("\0")[:2])
    text = Path(made["pr_text"]).read_text(encoding="utf-8")
    assert made["branch"] in text and TEST in text and "tools/calc.py" in text and "@someone" not in text
    assert made["cost_usd"] == 1.0
    branch, extra_trees = _left_behind(repo)
    assert branch and extra_trees == 0
    assert _sh(repo, "rev-parse", "main") == main and _sh(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("steps, why", [
    ([lambda tree: None], "no test"),
    ([GOOD_FIX], "only add test files"),
    ([_write("tests/test_old.py", "def test_old():\n    assert False\n")], "only add test files"),
    ([_write("tests/helper.py", "x = 1\n")], "only add test files"),
    ([_write("tests/conftest.py", "x = 1\n")], "may not touch"),
    ([GOOD_TEST, lambda tree: None], "nothing to fix"),
    ([GOOD_TEST, _write(TEST, "def test_add():\n    pass\n")], "changed tests"),
    ([GOOD_TEST, lambda tree: (tree / "tests" / "test_old.py").unlink()], "changed tests"),
    ([GOOD_TEST, _write("agent/evals.py", "x = 1\n")], "agent/evals.py"),
    ([GOOD_TEST, lambda tree: (tree / "agent" / "evals.py").rename(tree / "tools" / "e.py")], "agent/evals.py"),
    ([GOOD_TEST, _write(".github/workflows/x.yml", "x: 1\n")], ".github"),
    ([GOOD_TEST, _write("tools/big.py", "x = 1\n" * 500)], "lines"),
    ([_write(TEST, "x = 1\n" * 300), _write("tools/big.py", "x = 1\n" * 300)], "over 400 lines"),
    ([GOOD_TEST, lambda tree: (tree / "tools" / "bin.py").write_bytes(b"\0\1\2")], "binary"),
    ([GOOD_TEST, _write("tools/other.py", "x = 1\n")], "tests fail after"),
])
def test_what_is_refused_leaves_nothing(repo, on, steps, why):
    with pytest.raises(c.ContributionError, match=why):
        _run(repo, *steps)
    assert _left_behind(repo) == ("", 0)
    assert _sh(repo, "status", "--porcelain") == ""


@pytest.mark.skipif(os.name == "nt", reason="links need rights on Windows")
def test_a_link_is_refused(repo, on):
    with pytest.raises(c.ContributionError, match="link"):
        _run(repo, GOOD_TEST, lambda tree: (tree / "tools" / "l.py").symlink_to("/etc/hosts"))


def test_a_test_that_passes_already_shows_nothing(repo, on):
    with pytest.raises(c.ContributionError, match="passes without a fix"):
        _run(repo, GOOD_TEST, GOOD_FIX, run_tests=lambda tree, tests: (0, ""))


def test_a_test_that_cannot_run_shows_nothing(repo, on):
    with pytest.raises(c.ContributionError, match="does not run"):
        _run(repo, GOOD_TEST, GOOD_FIX, run_tests=lambda tree, tests: (1, f"ERROR collecting {TEST}: ImportError"))
    assert _left_behind(repo) == ("", 0)


@pytest.mark.parametrize("hide", [
    lambda tree: _sh(tree, "update-index", "--skip-worktree", "tools/calc.py"),
    lambda tree: _sh(tree, "update-index", "--assume-unchanged", "tools/calc.py"),
])
def test_a_fix_git_is_told_to_overlook_does_not_count(repo, on, hide):
    def step(tree):
        hide(tree)
        GOOD_FIX(tree)
        _write("tools/other.py", "x = 1\n")(tree)

    with pytest.raises(c.ContributionError, match="tests fail after"):
        _run(repo, GOOD_TEST, step)


def test_a_run_that_times_out_is_charged(repo, on):
    from agent.cost_ledger import ledger_path

    def attempt(*args, **kwargs):
        raise RuntimeError("timed out after 3600s")

    with pytest.raises(c.ContributionError, match="timed out"):
        c.contribute(BUG, repo=repo, attempt=attempt)
    assert json.loads(ledger_path().read_text(encoding="utf-8"))["cost_usd"] == 5.0


def test_the_agents_home_starts_no_work_of_its_own(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr("agent.eval_worker.prepare_home", lambda base, overrides: seen.update(overrides) or tmp_path / "h")
    monkeypatch.setattr("agent.eval_worker.run_spec_isolated", lambda spec, **kw: {})
    c._attempt("x", tmp_path, max_cost_usd=1.0)
    assert seen["contribute.enabled"] is False and seen["sleep.enabled"] is False


def test_the_agents_own_commits_are_judged_too(repo, on):
    def commits(tree):
        _write("agent/evals.py", "x = 1\n")(tree)
        _sh(tree, "commit", "-qam", "hidden")

    with pytest.raises(c.ContributionError, match="agent/evals.py"):
        _run(repo, GOOD_TEST, commits)


def test_its_commits_become_one(repo, on):
    def commits(tree):
        GOOD_FIX(tree)
        _sh(tree, "commit", "-qam", "mine")

    made = _run(repo, GOOD_TEST, commits)
    assert _sh(repo, "rev-list", "--count", f"main..{made['branch']}").strip() == "2"


def test_the_test_runners_own_file_is_no_change(repo, on):
    """scripts/run_tests_parallel.py rewrites test_durations.json, whoever runs it."""
    (repo / "test_durations.json").write_text("{}", encoding="utf-8")
    _sh(repo, "add", "-A")
    _sh(repo, "commit", "-qm", "durations")
    timed = _write("test_durations.json", '{"x": 1}')

    def run_tests(tree, tests):
        timed(tree)
        return _tests_pass_when_fixed(tree, tests)

    made = _run(repo, lambda t: (GOOD_TEST(t), timed(t)), lambda t: (GOOD_FIX(t), timed(t)), run_tests=run_tests)
    assert "test_durations" not in _sh(repo, "diff", "--name-only", "main", made["branch"])


def test_another_branch_is_refused(repo, on):
    with pytest.raises(c.ContributionError, match="another branch"):
        _run(repo, lambda tree: (GOOD_TEST(tree), _sh(tree, "switch", "-qc", "elsewhere")))


def test_a_failed_change_is_kept_as_a_patch(repo, on):
    with pytest.raises(c.ContributionError):
        _run(repo, GOOD_TEST, _write("tools/other.py", "other = 1\n"))
    (patch,) = c.drafts_dir().glob("*.patch")
    assert "other = 1" in patch.read_text(encoding="utf-8")


def test_off_by_default(repo, monkeypatch):
    from janus_cli.config import DEFAULT_CONFIG

    monkeypatch.setattr(c, "_config", lambda: DEFAULT_CONFIG["contribute"])
    prompts = []
    with pytest.raises(c.ContributionError, match="contribute.enabled"):
        _run(repo, GOOD_TEST, prompts=prompts)
    assert prompts == []


def test_the_kill_switch_stops_it_between_runs(repo, on):
    from agent.autonomy_guard import freeze

    prompts = []
    with pytest.raises(c.ContributionError, match="frozen"):
        _run(repo, lambda tree: (GOOD_TEST(tree), freeze("stop")), GOOD_FIX, prompts=prompts)
    assert len(prompts) == 1


def test_the_budget_covers_both_runs(repo, on):
    prompts = []
    _run(repo, GOOD_TEST, GOOD_FIX, cost=2.0, prompts=prompts)
    assert [left for _, left in prompts] == [5.0, 3.0]
    with pytest.raises(c.ContributionError, match="max_cost_usd"):
        _run(repo, GOOD_TEST, GOOD_FIX, cost=6.0)


@pytest.mark.parametrize("cap", [0, -1, "lots", None])
def test_no_budget_no_run(repo, on, cap):
    on["max_cost_usd"] = cap
    with pytest.raises(c.ContributionError, match="max_cost_usd"):
        _run(repo, GOOD_TEST)


def test_the_cost_counts_towards_the_spend_caps(repo, on):
    from agent.cost_ledger import ledger_path

    _run(repo, GOOD_TEST, GOOD_FIX)
    rows = [json.loads(line) for line in ledger_path().read_text(encoding="utf-8").splitlines()]
    assert sum(row["cost_usd"] for row in rows) == 1.0


def test_an_aborted_agent_is_an_error(repo, on):
    with pytest.raises(c.ContributionError, match="bad key"):
        c.contribute(BUG, repo=repo, attempt=lambda *a, **k: {"failed": True, "error": "bad key"})
    assert _left_behind(repo) == ("", 0)


def test_the_real_runner_runs_the_tests(repo):
    (repo / "scripts").mkdir()
    (repo / "scripts" / "run_tests_parallel.py").write_text(
        "import os, sys\nprint(sys.argv[1:], 'OPENAI_API_KEY' in os.environ)\nsys.exit(7)\n", encoding="utf-8")
    assert c._run_tests(repo, [TEST]) == (7, f"['{TEST}'] False\n")


def test_a_failure_before_a_long_traceback_still_counts(repo, on):
    """The runner prints each file's failures in full, one file after the other."""
    (repo / "scripts").mkdir()
    (repo / "scripts" / "run_tests_parallel.py").write_text(
        "import sys\n"
        "if 'a + b' in open('tools/calc.py', encoding='utf-8').read():\n"
        "    sys.exit(0)\n"
        "for test in sys.argv[1:]:\n"
        "    print('E  long ' * 2000)\n"
        "    print(f'FAILED {test}::test_x')\n"
        "sys.exit(1)\n", encoding="utf-8")
    _sh(repo, "add", "-A")
    _sh(repo, "commit", "-qm", "runner")
    prompts = []
    more = _write("tests/test_more.py", "def test_more():\n    assert False\n")
    assert _run(repo, lambda t: (GOOD_TEST(t), more(t)), GOOD_FIX, run_tests=c._run_tests, prompts=prompts)["branch"]
    assert len(prompts[1][0]) < 8000  # the agent gets only the end of it


def test_the_agent_cannot_push(repo, tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    _sh(repo, "remote", "add", "origin", str(remote))
    env = {k: v for k, v in {**os.environ, **c._NO_PUSH}.items() if v is not None}
    assert subprocess.run(["git", "push", "origin", "main"], cwd=repo, env=env, capture_output=True).returncode != 0
    for url in ("https://github.com/x/y", "git@github.com:x/y.git", "ssh://git@h/x"):
        _sh(repo, "remote", "set-url", "origin", url)
        shown = subprocess.run(["git", "remote", "get-url", "--push", "origin"], cwd=repo, env=env,
                               capture_output=True, text=True).stdout
        assert shown.startswith("/nonexistent/")


def test_crashing_tools_are_found_and_strangers_are_not(monkeypatch):
    from janus_state import SessionDB

    db = SessionDB()
    for sid, source in (("mine", "cli"), ("theirs", "telegram")):
        db.create_session(sid, source)
        for _ in range(3):
            tool = "read_file" if source == "cli" else "terminal"
            db.append_message(sid, "tool", json.dumps({"error": "Tool execution failed: KeyError: 'x'"}), tool_name=tool)
    db.append_message("mine", "tool", json.dumps({"error": "Tool execution failed: OSError: once"}), tool_name="patch")
    for _ in range(3):
        db.append_message("mine", "tool", json.dumps({"output": "Tool execution failed: KeyError: quoted"}), tool_name="patch")
    db.close()
    assert [f.id for f in c._crashing_tools()] == ["tool:read_file:KeyError"]


def test_failing_tasks_are_found_but_not_the_held_out(monkeypatch):
    from agent.evals import bundled_evals_dir, load_eval_specs, results_dir

    specs = {s.name: s for s in load_eval_specs(bundled_evals_dir())}
    results_dir().mkdir(parents=True)
    rows = [{"source_file": specs[n].source_file, "passed": False, "error": ""}
            for n in ("memory-port", "toolchain-each-pages", "log-summarizer")]
    (results_dir() / "1.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    (results_dir() / "2.jsonl").write_text(json.dumps({**rows[2], "passed": True}), encoding="utf-8")
    assert [f.id for f in c._failing_tasks()] == ["eval:memory-port"]


def test_the_command_line(monkeypatch, capsys):
    from janus_cli.contribute import cmd_contribute

    monkeypatch.setattr(c, "findings", lambda: [BUG])
    tried = []

    def fake(finding, *, say):
        tried.append(finding)
        raise c.ContributionError("no luck")

    monkeypatch.setattr(c, "contribute", fake)
    assert cmd_contribute(SimpleNamespace(finding=None, describe=None)) == 0
    assert BUG.id in capsys.readouterr().out and tried == []
    assert cmd_contribute(SimpleNamespace(finding="nope", describe=None)) == 1
    assert cmd_contribute(SimpleNamespace(finding=BUG.id, describe=None)) == 1
    assert cmd_contribute(SimpleNamespace(finding=None, describe="it  broke")) == 1
    assert [f.title for f in tried] == [BUG.title, "it broke"]
    assert "no luck" in capsys.readouterr().out
