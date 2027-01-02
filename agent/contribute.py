"""Janus fixes one bug of its own, as a branch for a person to review.

``janus contribute`` takes one finding and works on it in a git worktree of the
Janus checkout, in two runs of an agent in a process and home of its own:

1. write a test that fails because of the bug, in new test files only;
2. fix it, without touching any test.

Between and after them this module, not the agent, looks at what changed, runs
the test, and commits. A change outside what ``contribution_paths`` allows, a
test that didn't fail first, or one that doesn't pass ends it: the checkout and
branch are removed, and the change is kept as a patch file. What comes out of a
good run is a local branch and a drafted pull request text. Nothing is pushed.

The agent works as the user, on the user's machine: the worktree and the write
guard keep its files apart, but a command it runs is not sandboxed, so its
pushes are only made to fail, not made impossible.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from agent.contribution_paths import BRANCH_PREFIX, TRAILER, denied, is_test

logger = logging.getLogger(__name__)

_RUN_TIMEOUT_S = 3600.0
_TEST_TIMEOUT_S = 900
_MAX_CHANGED_LINES = 400
_MIN_REPEATS = 3
_RUNNER_FILE = "test_durations.json"  # rewritten by the test runner itself; never part of a change
_TOOL_CRASH_RE = re.compile(r"Tool execution failed: ([A-Za-z_]\w*): (.*)", re.S)
# No push from the agent's shell gets anywhere.
_NO_PUSH = {
    "GIT_CONFIG_COUNT": "4",
    **{f"GIT_CONFIG_KEY_{i}": "url./nonexistent/janus-contribute-does-not-push/.pushInsteadOf" for i in range(4)},
    **{f"GIT_CONFIG_VALUE_{i}": url for i, url in enumerate(("https://", "git@", "ssh://", "/"))},
    "GIT_TERMINAL_PROMPT": "0",
    "GH_TOKEN": None,
    "GITHUB_TOKEN": None,
}


class ContributionError(RuntimeError):
    """The contribution ended without a branch; the message says why."""


@dataclass(frozen=True)
class Finding:
    id: str
    title: str  # goes into the branch's commit and the pull request: nothing private in it
    detail: str = ""  # for the agent only


def _config() -> Dict[str, Any]:
    from janus_cli.config import load_config

    section = load_config().get("contribute")
    return section if isinstance(section, dict) else {}


def drafts_dir() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "contributions"


# -- what there is to fix ---------------------------------------------------


def _failing_tasks() -> List[Finding]:
    """Bundled tasks that failed the last time they ran; never a held-out one."""
    from agent.evals import bundled_evals_dir, load_eval_specs, results_dir

    last: Dict[str, Dict[str, Any]] = {}
    for path in sorted(results_dir().glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and not row.get("error"):
                last[str(row.get("source_file"))] = row
    found = []
    for spec in load_eval_specs(bundled_evals_dir()):
        row = last.get(str(spec.source_file))
        if row and not row.get("passed") and not spec.held_out:
            # Not the checks: an answer to them is no fix.
            found.append(Finding(f"eval:{spec.name}", f"Janus fails its bundled task {spec.name}",
                                 f"The task Janus was given:\n{spec.prompt}"))
    return found


def _learning_sources() -> List[str]:
    """The kinds of session sleep may learn from: a stranger's words must not set the work."""
    from agent.sleep import _config as sleep_config

    sources = sleep_config("sleep", "graduate_sources", ["cli"])
    return [str(s) for s in sources] if isinstance(sources, (list, tuple)) and sources else ["cli"]


def _crashing_tools() -> List[Finding]:
    """Janus's own tools that raised the same exception again and again."""
    from agent.untrusted_content import fence_untrusted
    from agent.redact import redact_sensitive_text
    from janus_state import SessionDB
    from tools.registry import discover_builtin_tools, registry

    discover_builtin_tools()
    db = SessionDB()
    try:
        sources = _learning_sources()
        rows = db.recent_tool_results("Tool execution failed: ", sources)
    finally:
        db.close()
    crashes: Dict[Tuple[str, str], List[str]] = {}
    for tool, content in rows:
        entry = registry._tools.get(tool)
        if entry is None or not getattr(entry.handler, "__module__", "").startswith("tools.") \
                or entry.toolset.startswith("mcp-"):
            continue
        try:
            error = json.loads(content).get("error")
        except (ValueError, TypeError, AttributeError):
            continue
        crash = _TOOL_CRASH_RE.search(error) if isinstance(error, str) else None
        if crash:
            crashes.setdefault((tool, crash.group(1)), []).append(crash.group(2))
    return [
        Finding(f"tool:{tool}:{kind}", f"The {tool} tool crashes with {kind}",
                f"Seen {len(said)} times. Its last message:\n"
                + fence_untrusted(redact_sensitive_text(said[0][:2000], force=True), "tool error"))
        for (tool, kind), said in sorted(crashes.items(), key=lambda item: -len(item[1]))
        if len(said) >= _MIN_REPEATS
    ]


def findings() -> List[Finding]:
    found: List[Finding] = []
    for look in (_crashing_tools, _failing_tasks):
        try:
            found += look()
        except Exception as exc:
            logger.warning("contribute: %s failed: %s", look.__name__, exc)
    return found


# -- the checkout ------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    from tools.delegation_worktree import _COMMIT_FLAGS

    done = subprocess.run(["git", *_COMMIT_FLAGS, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    if done.returncode != 0:
        raise ContributionError(f"git {args[0]} failed: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout


def janus_checkout() -> Path:
    """The git checkout this Janus runs from."""
    from tools.delegation_worktree import repo_root_for

    here = Path(__file__).resolve().parent.parent
    if repo_root_for(here) != here:
        raise ContributionError("Janus is not running from a git checkout of its own source")
    return here


def _base(repo: Path) -> str:
    for ref in ("refs/remotes/origin/main", "HEAD"):
        try:
            return _git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").strip()
        except ContributionError:
            continue
    raise ContributionError(f"{repo} has no commit to start from")


def _changes(tree: Path, since: str) -> List[Tuple[str, str, int]]:
    """(status letter, path, changed lines) of everything that differs from ``since``; stages it all."""
    _git(tree, "add", "-A")
    for name in _git(tree, "ls-tree", "--name-only", since, "--", _RUNNER_FILE).splitlines():
        _git(tree, "checkout", "-q", since, "--", name)
    raw = _git(tree, "diff", "--cached", "--no-renames", "--no-ext-diff", "--raw", "-z", since).split("\0")
    found = []
    counts: Dict[str, int] = {}
    for line in _git(tree, "diff", "--cached", "--no-renames", "--no-ext-diff", "--numstat", "-z", since).split("\0"):
        if line:
            added, gone, path = line.split("\t", 2)
            if not (added.isdigit() and gone.isdigit()):
                raise ContributionError(f"it changed a binary file: {path}")
            counts[path] = int(added) + int(gone)
    for meta, path in zip(raw[::2], raw[1::2]):
        old_mode, new_mode, _, _, status = meta.lstrip(":").split(" ")
        if {old_mode, new_mode} & {"120000", "160000"}:
            raise ContributionError(f"it changed a link or a submodule: {path}")
        found.append((status[:1], path, counts.get(path, 0)))
    return found


def _check_paths(changes: List[Tuple[str, str, int]]) -> None:
    bad = denied(path for _, path, _ in changes)
    if bad:
        raise ContributionError(f"it changed files it may not touch: {', '.join(bad)}")
    if sum(lines for _, _, lines in changes) > _MAX_CHANGED_LINES:
        raise ContributionError(f"the change is over {_MAX_CHANGED_LINES} lines")


def _commit(tree: Path, branch: str, since: str, message: str) -> str:
    """Everything that differs from ``since`` as one commit on it, however many the agent made."""
    if _git(tree, "symbolic-ref", "HEAD").strip() != f"refs/heads/{branch}":
        raise ContributionError("it switched to another branch")
    from tools.delegation_worktree import _commit_all

    _git(tree, "reset", "--soft", since)
    if not _commit_all(tree, message):
        raise ContributionError("the change could not be committed")
    return _git(tree, "rev-parse", "HEAD").strip()


# -- the runs -----------------------------------------------------------------


def _run_tests(tree: Path, tests: List[str]) -> Tuple[int, str]:
    """The repository's own runner on some test files: its exit code and output."""
    # As scripts/run_tests.sh sets it up, with the Python that runs Janus.
    keep = ("PATH", "HOME", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "USERPROFILE")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(TZ="UTC", LANG="C.UTF-8", LC_ALL="C.UTF-8", PYTHONHASHSEED="0")
    try:
        done = subprocess.run([sys.executable, "scripts/run_tests_parallel.py", *tests], cwd=tree, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=_TEST_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise ContributionError("the tests did not finish") from None
    return done.returncode, done.stdout + done.stderr


def _test_commit(
    repo: Path, commit: str, tests: List[str], run_tests: Callable[[Path, List[str]], Tuple[int, str]],
) -> Tuple[int, str]:
    """Run tests on a fresh checkout of a commit: what isn't in the branch must not help them pass."""
    where = Path(tempfile.mkdtemp(prefix="janus-contribute-test-")).resolve()
    tree = where / "janus"
    try:
        _git(repo, "worktree", "add", "-q", "--detach", str(tree), commit)
        return run_tests(tree, tests)
    finally:
        shutil.rmtree(where, ignore_errors=True)
        _git(repo, "worktree", "prune")


def _attempt(prompt: str, tree: Path, *, max_cost_usd: float) -> Dict[str, Any]:
    from agent.eval_worker import prepare_home, run_spec_isolated
    from agent.evals import EvalSpec
    from janus_constants import get_janus_home

    home = prepare_home(get_janus_home(), overrides={
        "terminal.backend": "local", "budget.session_cost_usd": max_cost_usd,
        # Its home has an empty ledger, so nothing in there may start work of its own.
        "contribute.enabled": False, "sleep.enabled": False})
    try:
        spec = EvalSpec(name="contribute", prompt=prompt, checks=[], toolsets=["terminal", "file"],
                        max_iterations=int(_config().get("max_iterations", 60)), use_context_files=True)
        return run_spec_isolated(spec, home=home, workspace=tree, timeout_s=_RUN_TIMEOUT_S,
                                 env={**_NO_PUSH, "TERMINAL_ENV": "local"})
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _charge(contribution: str, run: Dict[str, Any]) -> float:
    """Enter a run into the ledger the spend caps are counted from; its own home is gone."""
    from agent.cost_ledger import _unpriced_rate, record_turn
    from agent.evals import _run_cost_usd, _run_count

    tokens = [_run_count(run, key) or 0 for key in ("input_tokens", "output_tokens")]
    status, cost = str(run.get("cost_status") or ""), _run_cost_usd(run)
    if cost is None:
        cost = 0.0 if status == "included" else sum(tokens) / 1000.0 * _unpriced_rate()
    record_turn(contribution, str(run.get("model") or ""), input_tokens=tokens[0], output_tokens=tokens[1],
                cache_write_tokens=_run_count(run, "cache_write_tokens") or 0,
                cost_usd=cost, status=status)
    return cost


_RULES = (
    "You are working in a git worktree of Janus's own source, which is the current directory. Do not commit, switch "
    "branches or push: that is done for you afterwards. Run tests with "
    f"`{sys.executable} scripts/run_tests_parallel.py tests/path/test_file.py`."
)


def _test_prompt(finding: Finding) -> str:
    return (
        f"{_RULES}\n\nThe bug: {finding.title}\n{finding.detail}\n\n"
        "Find its cause in the source, then write a test that FAILS because of it, and would pass once it is fixed. "
        "Put it in a new file tests/.../test_<name>.py; change nothing else, and don't fix the bug yet. The test must "
        "check behaviour, need no network and no model. Run it and see it fail for that reason.\n"
        "If this is not a bug in Janus's source, or no test can show it, change nothing and say so."
    )


def _fix_prompt(finding: Finding, tests: List[str], output: str) -> str:
    return (
        f"{_RULES}\n\nThe bug: {finding.title}\n\nThis test shows it, and fails: {', '.join(tests)}\n"
        f"The end of its output:\n{output}\n\n"
        "Fix the cause in the source, with the smallest change that does it, and see the test pass. Don't touch any "
        "file under tests/. These can't be changed either, so a fix that needs one is no fix: evals, scripts, CI, "
        "dependencies, configuration of tools, safety and approval code, and the largest files (run_agent.py, cli.py, "
        "janus_state.py, gateway/runner.py, janus_cli/main.py and the like).\n"
        "End with two or three sentences on what the cause was and what you changed."
    )


def _nearby_tests(tree: Path, changed: List[str]) -> List[str]:
    """The existing tests named after the changed files."""
    found = set()
    for path in changed:
        if path.endswith(".py"):
            folder = Path("tests") / Path(path).parent
            found.update(p.relative_to(tree).as_posix() for p in (tree / folder).glob(f"test_{Path(path).stem}*.py"))
    return sorted(found)


def _pr_text(finding: Finding, branch: str, tests: List[str], changed: List[str], nearby: List[str], said: str) -> str:
    from agent.redact import redact_sensitive_text

    said = redact_sensitive_text(said.strip()[:3000], force=True).replace("@", "@​")
    also = f" These pass with it: {', '.join(f'`{t}`' for t in nearby)}." if nearby else ""
    return (
        f"# fix: {finding.title}\n\n"
        f"Written by Janus (`janus contribute`), for you to review. Branch: `{branch}`\n\n"
        f"## What it says it did\n\n{said or '(nothing)'}\n\n"
        f"## What was checked\n\n"
        f"- {', '.join(f'`{t}`' for t in tests)} failed before the fix and passes after it.{also}\n"
        f"- Only these files changed besides: {', '.join(f'`{p}`' for p in changed)}.\n"
        "- The full test suite was not run; CI does that.\n"
    )


# -- the whole of it ------------------------------------------------------------


def contribute(
    finding: Finding, *, repo: Optional[Path] = None, say: Callable[[str], None] = lambda text: None,
    attempt: Optional[Callable[..., Dict[str, Any]]] = None,
    run_tests: Optional[Callable[[Path, List[str]], Tuple[int, str]]] = None,
) -> Dict[str, Any]:
    """Try to fix ``finding``; ``{branch, pr_text, cost_usd}``, or ContributionError."""
    from agent.autonomy_guard import blocked_reason

    settings = _config()
    if settings.get("enabled") is not True:
        raise ContributionError("it is off; turn it on with `janus config set contribute.enabled true`")
    try:
        budget = float(settings.get("max_cost_usd", 5.0))
    except (TypeError, ValueError):
        budget = 0.0
    if budget <= 0:
        raise ContributionError("contribute.max_cost_usd must be above 0")
    attempt, run_tests = attempt or _attempt, run_tests or _run_tests
    repo = repo or janus_checkout()
    base = _base(repo)
    name = f"{re.sub(r'[^a-z0-9]+', '-', finding.id.lower()).strip('-')[:40]}-{uuid.uuid4().hex[:6]}"
    branch = f"{BRANCH_PREFIX}{name}"
    drafts_dir().mkdir(parents=True, exist_ok=True)
    tree = Path(tempfile.mkdtemp(prefix="janus-contribute-")).resolve() / "janus"
    _audit("contribute_start", {"finding": finding.id, "branch": branch})
    spent = 0.0

    def agent_run(prompt: str) -> str:
        nonlocal spent
        stop = blocked_reason()
        if stop:
            raise ContributionError(stop)
        if spent >= budget:
            raise ContributionError(f"it has cost ${spent:.2f}, and contribute.max_cost_usd is ${budget:.2f}")
        try:
            run = attempt(prompt, tree, max_cost_usd=budget - spent)
        except ContributionError:
            raise
        except Exception as exc:
            if "timed out" in str(exc):  # it worked for an hour, and took what it cost with it
                from agent.cost_ledger import record_turn

                record_turn(f"contribute-{name}", "", cost_usd=budget - spent, status="estimated")
                spent = budget
            raise ContributionError(f"the agent could not run: {exc}") from exc
        spent += _charge(f"contribute-{name}", run)
        if run.get("failed"):
            raise ContributionError(f"the agent could not run: {run.get('error') or 'it was aborted'}")
        return str(run.get("final_response") or "")

    done = False
    try:
        stop = blocked_reason()
        if stop:
            raise ContributionError(stop)
        _git(repo, "worktree", "add", "-q", "-b", branch, str(tree), base)

        say("Writing a test that shows the bug...")
        said = agent_run(_test_prompt(finding))
        changes = _changes(tree, base)
        if not changes:
            raise ContributionError(f"it wrote no test. It said: {said[:500]}")
        _check_paths(changes)
        wrong = [path for status, path, _ in changes if status != "A" or not is_test(path)]
        if wrong:
            raise ContributionError(f"before the test it may only add test files, but it changed {', '.join(wrong)}")
        tests = sorted(path for _, path, _ in changes)
        tested = _commit(tree, branch, base, f"test: {finding.title}\n\n{TRAILER} {finding.id}")
        code, output = _test_commit(repo, tested, tests, run_tests)
        if code == 0:
            raise ContributionError("the test it wrote passes without a fix")
        # A file that can't even be read shows no bug: adding what it imports would "fix" it.
        if any(f"FAILED {test}" not in output for test in tests):
            raise ContributionError(f"its test does not run, so it shows nothing:\n{output[-1500:]}")

        say("Fixing it...")
        said = agent_run(_fix_prompt(finding, tests, output[-4000:]))
        changes = _changes(tree, tested)
        if not changes:
            raise ContributionError(f"it changed nothing to fix the bug. It said: {said[:500]}")
        _check_paths(changes)
        touched = [path for _, path, _ in changes if path.startswith("tests/")]
        if touched:
            raise ContributionError(f"it changed tests to get them to pass: {', '.join(touched)}")
        _check_paths(_changes(tree, base))  # the limits hold for the test and the fix together
        fixed = _commit(tree, branch, tested, f"fix: {finding.title}\n\n{TRAILER} {finding.id}")

        say("Running the tests...")
        changed = [path for _, path, _ in changes]
        nearby = _nearby_tests(tree, changed)
        code, output = _test_commit(repo, fixed, [*tests, *nearby], run_tests)
        if code != 0:
            raise ContributionError(f"the tests fail after the fix:\n{output[-1500:]}")
        if _git(tree, "rev-parse", f"refs/heads/{branch}").strip() != fixed:
            raise ContributionError("running its tests moved the branch")
        text = drafts_dir() / f"{name}.md"
        text.write_text(_pr_text(finding, branch, tests, changed, nearby, said), encoding="utf-8")
        done = True
        _audit("contribute_done", {"finding": finding.id, "branch": branch, "commit": fixed})
        return {"branch": branch, "pr_text": str(text), "cost_usd": round(spent, 6)}
    except ContributionError as exc:
        _audit("contribute_failed", {"finding": finding.id, "why": str(exc)[:300]})
        raise
    finally:
        _clean_up(repo, tree, branch, base, name, keep_branch=done)


def _clean_up(repo: Path, tree: Path, branch: str, base: str, name: str, *, keep_branch: bool) -> None:
    """Remove the checkout; of a failed attempt, the branch too, with its change kept as a patch."""
    try:
        if tree.is_dir() and not keep_branch:
            _git(tree, "add", "-A")
            patch = _git(tree, "diff", "--cached", "--no-ext-diff", base)
            if patch:
                (drafts_dir() / f"{name}.patch").write_text(patch, encoding="utf-8")
    except Exception as exc:
        logger.warning("contribute: the failed change was not saved: %s", exc)
    commands = [("worktree", "remove", "--force", str(tree))] if tree.exists() else []
    commands.append(("worktree", "prune"))  # what could not be removed must not hold on to the branch
    if not keep_branch:
        commands.append(("branch", "-D", branch))
    for command in commands:
        if command[1] == "prune":
            shutil.rmtree(tree.parent, ignore_errors=True)
        try:
            _git(repo, *command)
        except Exception as exc:
            logger.debug("contribute: %s", exc)


def _audit(kind: str, data: Dict[str, Any]) -> None:
    try:
        from agent.audit_log import append_event

        append_event(kind, data)
    except Exception as exc:
        logger.debug("contribute: not in the audit log: %s", exc)
