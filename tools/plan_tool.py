"""propose_plan tool — Plan Mode.

Backed by agent/plan_mode.py. The agent calls this for hard, multi-step,
state-changing work BEFORE executing: it records the plan to a per-session store
and returns the formatted plan plus an approval prompt. The agent presents that and
yields the turn (same flow as the clarify gateway); on the user's "go" it executes,
seeding the todo list from the steps.
"""
import json

from tools.registry import registry


def propose_plan(steps, task_id: str = None, done_when=None) -> str:
    try:
        from agent.plan_mode import record_plan, record_criteria, format_plan
        from agent.verifier import clean_commands
        if isinstance(steps, str):
            steps = [steps]
        cleaned = record_plan(task_id or "default", list(steps or []))
        if not cleaned:
            return json.dumps({"success": False, "error": "no plan steps provided"})
        commands = clean_commands(done_when)
        record_criteria(task_id or "default", commands)
        return format_plan(cleaned, commands)
    except Exception as exc:
        return json.dumps({"success": False, "error": str(exc)})


def _plan_mode_on() -> bool:
    """The description below says to stop and wait for "go", so the tool itself
    has to go away with Plan mode. ``/plan`` still works: it asks in the message.
    """
    from agent import plan_mode
    return plan_mode.enabled()


registry.register(
    name="propose_plan",
    toolset="memory",
    schema={
        "name": "propose_plan",
        "description": (
            "Propose a step-by-step PLAN and wait for the user's approval BEFORE "
            "executing. Call this first for any hard, multi-step, state-changing "
            "task (editing files, running commands, deploying, migrating). After "
            "calling it, present the plan and STOP — do not start executing until "
            "the user replies 'go' or adjusts it. Keep simple one-step work immediate."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ordered, concrete steps you intend to take.",
                },
                "done_when": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional: shell commands that exit 0 once the work is done (tests, build, lint). "
                        "Run each exactly as written after your last change."
                    ),
                },
            },
            "required": ["steps"],
        },
    },
    handler=lambda args, **kw: propose_plan(
        steps=args.get("steps", []), task_id=kw.get("task_id"), done_when=args.get("done_when"),
    ),
    check_fn=_plan_mode_on,
)
