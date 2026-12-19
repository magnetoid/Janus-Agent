"""`janus self-improve show` on a compiled-tool proposal: review, then one live run."""
import os
import shutil
import subprocess
import sys

import pytest

from agent import self_improve as si
from janus_cli.main import _show_tool_proposal
from tests.agent.compile_helpers import make_bundle

FIXED = ("VERDICTS = ('healthy', 'down')\n"
         "def gather(home): return {'n': 1}\n"
         "def assess(e): return {'verdict': 'healthy', 'why': ['fixed']}\n")
CRASH = FIXED.replace("return {'n': 1}", "raise RuntimeError('boom')")
HANG = "import time\n" + FIXED.replace("return {'n': 1}", "time.sleep(60)")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / ".janus"
    h.mkdir()
    monkeypatch.setenv("JANUS_HOME", str(h))
    monkeypatch.setattr(si, "enabled", lambda config=None: True)
    return h


def _proposal(home, tool=FIXED):
    bundle = make_bundle(home / "learning" / "compile" / "b1", tool, cases=[])
    (bundle / "REVIEW.md").write_text("# Proposed tool: fixed — a test\n\nbody\n", encoding="utf-8")
    return si.propose("tool", "plugins/compiled-fixed", str(bundle)), bundle


needs_sandbox = pytest.mark.skipif(not shutil.which("sandbox-exec"), reason="macOS sandbox only")


@needs_sandbox
def test_show_tool_prints_review_and_live_result(home):
    rec, _ = _proposal(home)
    r = subprocess.run([sys.executable, "-m", "janus_cli.main", "self-improve", "show", rec["id"]],
                       capture_output=True, text=True, env=dict(os.environ, JANUS_HOME=str(home)),
                       timeout=120)
    assert r.returncode == 0, r.stderr
    assert "# Proposed tool: fixed" in r.stdout and "read-only" in r.stdout
    assert '"verdict": "healthy"' in r.stdout


@needs_sandbox
@pytest.mark.parametrize("tool,expect", [(CRASH, "boom"), (HANG, "timed out")])
def test_show_tool_reports_crash_and_hang(home, capsys, tool, expect):
    rec, _ = _proposal(home, tool)
    assert _show_tool_proposal(rec, run=True, timeout=2) == 0
    assert expect in capsys.readouterr().out


def test_show_no_run_does_not_execute(home, capsys):
    marker = home / "ran"
    tool = f"from pathlib import Path\nPath({str(marker)!r}).open('a')\n" + FIXED
    rec, _ = _proposal(home, tool)
    assert _show_tool_proposal(rec, run=False) == 0
    assert not marker.exists() and "# Proposed tool" in capsys.readouterr().out


def test_show_refuses_a_tool_that_fails_the_check(home, capsys):
    rec, _ = _proposal(home, "import socket\n" + FIXED)
    assert _show_tool_proposal(rec, run=True) == 1
    assert "refused" in capsys.readouterr().out


def test_show_missing_bundle_fails(home, capsys):
    rec = si.propose("tool", "plugins/compiled-fixed", str(home / "nope"))
    assert _show_tool_proposal(rec, run=True) == 1
    assert "bundle missing" in capsys.readouterr().out


def test_show_skill_proposal_unchanged(home):
    rec = si.propose("skill", "skills/.drafts/x/SKILL.md", "SKILL BODY")
    r = subprocess.run([sys.executable, "-m", "janus_cli.main", "self-improve", "show", rec["id"]],
                       capture_output=True, text=True, env=dict(os.environ, JANUS_HOME=str(home)),
                       timeout=120)
    assert "--- proposed content ---" in r.stdout and "SKILL BODY" in r.stdout
