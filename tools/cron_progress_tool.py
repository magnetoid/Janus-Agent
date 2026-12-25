"""cron_progress — let a scheduled job's run record what it really did.

Only cron runs of jobs that opted in to the reliability engine get this tool
(see cron/progress.py and cron/scheduler.py). Its toolset is off on every
platform by default, and the handler refuses to work outside such a run.
No ``check_fn``: check results are cached process-wide, so they cannot
depend on the per-run context.
"""

from __future__ import annotations

import json

from cron.progress import STATUSES, current_run, record_progress
from tools.registry import registry

CRON_PROGRESS_SCHEMA = {
    "name": "cron_progress",
    "description": (
        "Record progress of this scheduled job's run so the scheduler can check it "
        "and, after a failure, resume instead of redoing work. Call it right after "
        "each step is really done (status=done, step=<the step name the job uses>, "
        "data=what you made: url, ids, file paths, one recipient per call for mail). "
        "Call status=blocked with a reason when you cannot go on without the user "
        "(missing login, approval, access), or status=skipped with a reason when "
        "there is nothing to do this time."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": list(STATUSES)},
            "step": {"type": "string", "description": "Step name, e.g. images, publish, send"},
            "data": {"type": "object", "description": "What the step made (url, ids, files, to)"},
            "reason": {"type": "string", "description": "Why the run is blocked or skipped"},
        },
        "required": ["status"],
    },
}


def cron_progress(args: dict, **_kw) -> str:
    run = current_run()
    if run is None:
        return json.dumps({
            "success": False,
            "error": "cron_progress only works inside a scheduled (cron) job run.",
        })
    job_id, run_id = run
    try:
        receipt = record_progress(
            job_id,
            run_id,
            step=args.get("step"),
            status=str(args.get("status") or ""),
            data=args.get("data"),
            reason=args.get("reason"),
        )
    except ValueError as exc:
        return json.dumps({"success": False, "error": str(exc)})
    declared = receipt.get("declared")
    return json.dumps({
        "success": True,
        "steps_recorded": len(receipt.get("steps") or []),
        "declared": declared.get("status") if isinstance(declared, dict) else None,
    })


registry.register(
    name="cron_progress",
    toolset="cron_progress",
    schema=CRON_PROGRESS_SCHEMA,
    handler=cron_progress,
    emoji="🧾",
)
