"""Every process that builds an agent loads the built-in tools first.

``import model_tools`` doesn't load them; each entry point has to. One that
forgets gives its agent the handful of tools other imports happen to bring in,
with no error. Each entry point runs here in a process of its own, as in real
use, stopped where it would start the agent.
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# Each body runs one entry point, which must reach ``report()``.
ENTRY_POINTS = {
    "eval_worker": """
        import io
        from agent import eval_worker, evals
        evals._default_agent_runner = lambda spec: report()
        payload = {"spec": {"name": "t", "prompt": "p", "checks": []}}
        sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()))
        eval_worker.child_main([out + ".result"])
    """,
    "cron_job_process": """
        import io
        import cron.scheduler
        from cron import profile_job
        def job(job):
            report()
            return True, "", "", None
        cron.scheduler._run_job_impl = job
        payload = {"job": {}, "cron_home": os.environ["JANUS_HOME"]}
        sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()))
        profile_job.main([out + ".result"])
    """,
    "tui_gateway": """
        import io
        from tui_gateway import entry
        entry.dispatch = lambda req: report()
        sys.stdin = io.StringIO('{"method": "x"}\\n')
        entry.main()
    """,
    "acp": """
        try:
            import acp
        except ImportError:
            print("SKIP: acp is not installed")
            sys.exit(0)
        from acp_adapter import entry
        async def serve(*args, **kwargs):
            report()
        acp.run_agent = serve
        sys.argv = ["janus-acp"]
        entry.main()
    """,
    "run_agent": """
        import run_agent
        class Agent:
            def __init__(self, *args, **kwargs):
                report()
                sys.exit(0)
        run_agent.AIAgent = Agent
        run_agent.main(query="hi")
    """,
}

PRELUDE = """
import json, os, sys
out = sys.argv[1]
def report():
    from tools.registry import registry
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(sorted(registry.get_all_tool_names()), fh)
"""


@pytest.mark.timeout(180)
@pytest.mark.parametrize("name", sorted(ENTRY_POINTS))
def test_entry_point_loads_the_builtin_tools(name, tmp_path):
    out = tmp_path / "tools.json"
    home = tmp_path / "home"
    home.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", PRELUDE + textwrap.dedent(ENTRY_POINTS[name]), str(out)],
        cwd=REPO,
        env={**os.environ, "JANUS_HOME": str(home), "PYTHONPATH": str(REPO)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=150,
    )
    if "SKIP:" in proc.stdout:
        pytest.skip(proc.stdout.strip())
    assert out.exists(), f"never started the agent:\n{proc.stdout}\n{proc.stderr}"
    loaded = set(json.loads(out.read_text(encoding="utf-8")))
    assert {"memory", "read_file", "patch", "terminal", "todo"} <= loaded
