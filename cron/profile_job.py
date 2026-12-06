"""Run one cron job in its own process, under the JANUS_HOME it is given.

The scheduler starts this module for jobs pinned to another profile and for
agent jobs with a workdir (see ``cron.scheduler.run_job``). It passes
``{"job": ..., "cron_home": ...}`` as JSON on stdin and the path of a result
file as the only argument, with ``JANUS_HOME`` set to the job's home: the
profile's, or the scheduler's own for a workdir job. A profile job loads that
profile's ``.env`` and ``config.yaml`` here, and an agent workdir job points
``TERMINAL_CWD`` at its workdir here, so neither reaches the scheduler's own
process: the gateway or desktop backend, where other cron jobs and live chats
run. Cron storage stays the scheduler's (``cron_home``): that is where the
scheduler saves outputs, so the job's previous runs and ``context_from``
sources are read from there, and the agent's cronjob tool edits the
scheduler's jobs.

The result file holds the ``(success, output, final_response, error)`` that
``_run_job_impl`` returned, or the exception it raised. Anything the job
prints goes to stdout, which the scheduler keeps only for error reports.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path


def _write_result(path: Path, result: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(result), encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: cron.profile_job RESULT_PATH < payload.json", file=sys.stderr)
        return 2
    result_path = Path(argv[0])
    payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    job = payload["job"]

    # Log to this profile's logs/, like `janus -p <profile>` would.
    try:
        from janus_logging import setup_logging

        setup_logging(mode="cron")
    except Exception:
        pass

    from cron.jobs import use_cron_home
    from cron.scheduler import _run_job_impl

    try:
        # A fresh process: without this the agent gets only a few of its tools.
        from tools.registry import discover_builtin_tools

        discover_builtin_tools()
        with use_cron_home(payload["cron_home"]):
            success, output, final_response, error = _run_job_impl(job)
    except Exception as exc:
        result: dict = {"exception": f"{type(exc).__name__}: {exc}"}
    else:
        result = {
            "success": bool(success),
            "output": output,
            "final_response": final_response,
            "error": error,
        }
    _write_result(result_path, result)

    # The scheduler takes the result and goes on. This process stays up for
    # the job's background delegations: they run on daemon threads, which
    # would die with it, while in the gateway they outlive the job.
    from agent.background_delegation import wait_until_settled

    wait_until_settled()
    return 0


# Seconds the process may spend shutting down once the job is done.
EXIT_GRACE_SECONDS = 30.0


def run(argv: list[str] | None = None) -> None:
    """Process entry point: run the job, then make sure the process ends.

    A tool or API call stuck past the inactivity timeout leaves a non-daemon
    worker thread behind. In the scheduler's process that thread just leaked;
    here it would keep the process alive at exit, and the scheduler waiting
    on it, so the process exits anyway after EXIT_GRACE_SECONDS.
    """
    code = main(sys.argv[1:] if argv is None else argv)
    timer = threading.Timer(EXIT_GRACE_SECONDS, os._exit, args=(code,))
    timer.daemon = True
    timer.start()
    sys.exit(code)


if __name__ == "__main__":
    run()
