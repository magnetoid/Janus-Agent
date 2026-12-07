"""Which files a change Janus writes to its own code may touch.

Used by ``janus contribute`` on the diff it made, and by CI on the pull request
(``.github/workflows/contribution-paths.yml``), where it runs as a script from
the base branch. So it needs nothing but the standard library, and the change
under test can't alter the copy that judges it.

The list is what decides whether a change is good, what limits what Janus may
do on its own, what runs outside the tests, and the files too big to change
safely. See docs/self-improvement-evaluation-2026.md, section 6.
"""
from __future__ import annotations

import fnmatch
import json
import sys
from typing import Iterable, List

BRANCH_PREFIX = "janus-contribute/"
TRAILER = "Janus-Contribution:"

# ``*`` also matches ``/``. Compared in lower case: some file systems don't tell the difference.
_DENIED = (
    # What judges the work.
    "evals/*", "agent/eval*", "agent/verifier.py", "agent/evidence.py", "agent/check_commands.py",
    "agent/completion_gate.py", "agent/turn_result.py", "agent/outcome_tracker.py", "agent/learning_gain.py",
    "agent/skill_verifier.py", "agent/twin_review.py", "agent/deliberation.py", "janus_cli/evals.py",
    "*conftest.py", "pytest.ini", "*/pytest.ini", "tox.ini", "setup.cfg", "scripts/*",
    # What CI and installs run.
    ".*", "*/.*", "pyproject.toml", "setup.py", "manifest.in", "uv.lock", "*requirements*.txt", "*package.json",
    "*package-lock.json", "*dockerfile*", "docker/*", "nix/*", "flake.*", "*.pth", "*sitecustomize.py",
    "*usercustomize.py", "tools/lazy_deps.py",
    # What limits it.
    "agent/self_improve.py", "agent/self_improvement_governor.py", "agent/autonomy_guard.py", "agent/cost_ledger.py",
    "agent/audit_log.py", "agent/proposer.py", "agent/contribut*", "janus_cli/contribut*", "agent/file_safety.py",
    "agent/iteration_budget.py", "agent/tool_guardrails.py", "agent/untrusted_content.py", "agent/redact.py",
    "agent/feature_flags.py", "agent/learning_drafts.py", "agent/sleep*.py", "agent/store_lock.py",
    "agent/runtime_cwd.py", "janus_constants.py", "tools/delegation_worktree.py", "*makefile", "tools/approval.py",
    "tools/threat_patterns.py", "tools/*guard*", "tools/*security*",
    "janus_cli/autonomy*", "janus_cli/auth.py", "agent/credential*",
    # What the model is told about itself and its work.
    "agents.md", "*/agents.md", "claude.md", "*/claude.md",
    # Too big to change safely.
    "run_agent.py", "cli.py", "janus_state.py", "model_tools.py", "toolsets.py", "agent/conversation_loop.py",
    "agent/auxiliary_client.py", "gateway/runner.py", "gateway/run.py", "tui_gateway/server.py", "janus_cli/main.py",
    "janus_cli/config.py", "janus_cli/gateway.py", "janus_cli/kanban_db.py", "janus_cli/web_server.py",
)


def is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") and name.startswith("test_") and name.endswith(".py")


def denied(paths: Iterable[str]) -> List[str]:
    """Those of ``paths`` (from the repository's root, with ``/``) a contribution may not touch."""
    bad = []
    for path in paths:
        plain = path.lower()
        odd = not path.isprintable() or "\\" in path or ".." in path.split("/") or path.startswith("/")
        if odd or any(fnmatch.fnmatchcase(plain, pattern) for pattern in _DENIED):
            bad.append(path)
    return bad


def main() -> int:
    """Check the paths on stdin, one JSON string per line."""
    paths = [json.loads(line) for line in sys.stdin if line.strip()]
    if not paths:
        print("No paths to check: refusing.")
        return 1
    bad = denied(paths)
    for path in bad:
        print(f"A change Janus wrote may not touch {path!r}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
