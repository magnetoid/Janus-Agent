"""Which files a change Janus wrote to itself may touch, here and in CI."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agent import contribution_paths as cp

ROOT = Path(cp.__file__).resolve().parent.parent


@pytest.mark.parametrize("path", [
    "evals/tasks/memory-port/task.yaml", "agent/evals.py", "agent/eval_worker.py", "agent/verifier.py",
    ".github/workflows/tests.yml", ".github/workflows/contribution-paths.yml", "agent/self_improvement_governor.py",
    "agent/autonomy_guard.py", "agent/cost_ledger.py", "agent/self_improve.py", "agent/audit_log.py",
    "agent/contribution_paths.py", "agent/contribute.py", "janus_cli/contribute.py", "run_agent.py", "cli.py",
    "gateway/runner.py", "janus_cli/main.py", "tests/conftest.py", "tests/agent/conftest.py", "scripts/run_tests.sh",
    "pyproject.toml", "uv.lock", "janus_constants.py", "tools/delegation_worktree.py", "agent/sleep.py", "apps/desktop/package.json", "tools/approval.py", "Agent/Evals.py",
    "agent/../agent/evals.py", "/etc/passwd", "tools\\approval.py", "tools/a\nb.py", "web/.env",
])
def test_denied(path):
    assert cp.denied(["tools/x.py", path]) == [path]


@pytest.mark.parametrize("path", [
    "tools/web_tools.py", "agent/display.py", "tests/tools/test_new_bug.py", "gateway/platforms/slack.py",
    "website/docs/user-guide/features/goals.md",
])
def test_allowed(path):
    assert cp.denied([path]) == []


def test_every_file_named_is_there():
    """A renamed file must not drop off the list unnoticed."""
    optional = {"tox.ini", "setup.cfg", "pytest.ini", "uv.lock", "manifest.in", "agents.md", "claude.md"}
    names = {p.relative_to(ROOT).as_posix().lower() for folder in ("", "agent", "janus_cli", "tools", "gateway", "tui_gateway")
             for p in (ROOT / folder).iterdir() if p.is_file()}
    missing = [p for p in cp._DENIED if "*" not in p and p not in optional and p not in names]
    assert missing == []


def _script(lines):
    # -I -S: as bare as the CI runner's Python.
    return subprocess.run([sys.executable, "-I", "-S", str(ROOT / "agent" / "contribution_paths.py")], input=lines,
                          capture_output=True, text=True).returncode


def test_as_the_script_ci_runs():
    assert _script(json.dumps("tools/x.py") + "\n") == 0
    assert _script(json.dumps("tools/x.py") + "\n" + json.dumps("agent/evals.py") + "\n") == 1
    assert _script("") == 1
    assert _script("not json") != 0


def test_ci_runs_nothing_of_the_pull_request():
    workflow = yaml.safe_load((ROOT / ".github/workflows/contribution-paths.yml").read_text(encoding="utf-8"))
    assert list(workflow[True]) == ["pull_request_target"]  # YAML reads "on" as True
    assert set(workflow["permissions"].values()) == {"read"}
    (job,) = workflow["jobs"].values()
    checkout, check = job["steps"]
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert "${{" not in check["run"]
    assert cp.BRANCH_PREFIX + "*" in check["run"] and f"'^{cp.TRAILER}'" in check["run"]
