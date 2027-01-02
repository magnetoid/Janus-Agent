"""Tool-call execution — sequential and concurrent dispatch.

Both AIAgent methods (``_execute_tool_calls_sequential`` and
``_execute_tool_calls_concurrent``) live here as module-level
functions that take the parent ``AIAgent`` as their first argument.

``run_agent`` keeps thin wrappers so existing call sites work; tests
that patch ``run_agent._set_interrupt`` are honored because the
extracted functions reach back through the ``run_agent`` module via
``_ra()`` for that symbol.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import random
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from agent.display import (
    KawaiiSpinner,
    build_tool_preview as _build_tool_preview,
    compose_spinner_message,
    get_cute_tool_message as _get_cute_tool_message_impl,
    get_tool_emoji as _get_tool_emoji,
    _detect_tool_failure,
)
from agent.script_library import nudge as script_note
from agent.script_runs import record_call as record_script_run
from agent.tool_guardrails import ToolGuardrailDecision
from agent.tool_dispatch_helpers import (
    _is_destructive_command,
    _is_multimodal_tool_result,
    _multimodal_text_summary,
    _append_subdir_hint_to_multimodal,
    make_tool_result_message,
)
from tools.terminal_tool import (
    get_active_env,
)
from tools.thread_context import propagate_context_to_thread
from tools.tool_result_storage import (
    maybe_persist_tool_result,
    enforce_turn_budget,
)

logger = logging.getLogger(__name__)

# Maximum number of concurrent worker threads for parallel tool execution.
# Mirrors the constant in ``run_agent`` for tests/imports that look here.
_MAX_TOOL_WORKERS = 8


def _ra():
    """Lazy reference to ``run_agent`` so patches like ``run_agent._set_interrupt`` work."""
    import run_agent
    return run_agent


def _emit_terminal_post_tool_call(
    agent,
    *,
    function_name: str,
    function_args: dict,
    result: Any,
    effective_task_id: str,
    tool_call_id: str,
    duration_ms: int = 0,
    status: str | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
    middleware_trace: Optional[list[dict[str, Any]]] = None,
) -> None:
    try:
        from model_tools import _emit_post_tool_call_hook
        _emit_post_tool_call_hook(
            function_name=function_name,
            function_args=function_args,
            result=result,
            task_id=effective_task_id or "",
            session_id=getattr(agent, "session_id", "") or "",
            tool_call_id=tool_call_id or "",
            turn_id=getattr(agent, "_current_turn_id", "") or "",
            api_request_id=getattr(agent, "_current_api_request_id", "") or "",
            duration_ms=duration_ms,
            status=status,
            error_type=error_type,
            error_message=error_message,
            middleware_trace=list(middleware_trace or []),
        )
    except Exception:
        pass


def _cancelled_tool_result(reason: str = "user interrupt") -> str:
    return json.dumps(
        {
            "error": f"Tool execution cancelled by {reason}",
            "status": "cancelled",
        },
        ensure_ascii=False,
    )


def _emit_cancelled_terminal_post_tool_call(
    agent,
    *,
    function_name: str,
    function_args: dict,
    effective_task_id: str,
    tool_call_id: str,
    start_time: float,
    reason: str = "user interrupt",
    error_type: str = "keyboard_interrupt",
    middleware_trace: Optional[list[dict[str, Any]]] = None,
) -> str:
    result = _cancelled_tool_result(reason)
    _emit_terminal_post_tool_call(
        agent,
        function_name=function_name,
        function_args=function_args,
        result=result,
        effective_task_id=effective_task_id,
        tool_call_id=tool_call_id,
        duration_ms=int((time.time() - start_time) * 1000),
        status="cancelled",
        error_type=error_type,
        error_message=f"Tool execution cancelled by {reason}",
        middleware_trace=list(middleware_trace or []),
    )
    return result


def _tool_search_scoped_names(agent) -> frozenset:
    """Return the deferrable tool names the session may invoke via tool_call.

    The Tool Search unwrap dispatches the underlying tool directly, bypassing
    the bridge branch (and its scope check) in
    ``model_tools.handle_function_call``. To keep a restricted-toolset session
    (subagent, kanban worker, curated gateway session) from reaching tools it
    was never granted, the unwrap validates the underlying name against this
    set: the deferrable subset of the session's own enabled/disabled toolset
    scope.

    Result is cached on the agent and refreshed when the tool registry's
    generation changes (e.g. an MCP server reconnects), so the common case is
    a dict lookup, not a full tool-defs rebuild on every tool call.
    """
    try:
        import model_tools
        from tools import tool_search as _ts
        from tools.registry import registry as _registry
    except Exception:
        return frozenset()

    enabled = getattr(agent, "enabled_toolsets", None)
    disabled = getattr(agent, "disabled_toolsets", None)
    cache_key = (
        getattr(_registry, "_generation", 0),
        frozenset(enabled) if enabled is not None else None,
        frozenset(disabled) if disabled is not None else None,
    )
    cached = getattr(agent, "_tool_search_scope_cache", None)
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    try:
        scoped_defs = model_tools.get_tool_definitions(
            enabled_toolsets=enabled,
            disabled_toolsets=disabled,
            quiet_mode=True,
            skip_tool_search_assembly=True,
        ) or []
        names = _ts.scoped_deferrable_names(scoped_defs)
    except Exception:
        names = frozenset()
    try:
        agent._tool_search_scope_cache = (cache_key, names)
    except Exception:
        pass
    return names


def session_tool_names(agent) -> Optional[list[str]]:
    """Every tool the session may run, also the ones the tool search keeps back.

    ``valid_tool_names`` is what the model sees. ``execute_code`` builds its sandbox
    from this list, and a tool left out of the schemas is still the session's to use.
    """
    names = set(agent.valid_tool_names or ())
    if "tool_call" in names:
        names |= _tool_search_scoped_names(agent)
    return list(names) or None


def _apply_tool_request_middleware_for_agent(
    agent,
    *,
    function_name: str,
    function_args: dict,
    effective_task_id: str,
    tool_call_id: str,
) -> tuple[dict, list[dict[str, Any]]]:
    try:
        from janus_cli.middleware import apply_tool_request_middleware

        result = apply_tool_request_middleware(
            function_name,
            function_args,
            task_id=effective_task_id or "",
            session_id=getattr(agent, "session_id", "") or "",
            tool_call_id=tool_call_id or "",
            turn_id=getattr(agent, "_current_turn_id", "") or "",
            api_request_id=getattr(agent, "_current_api_request_id", "") or "",
        )
        payload = result.payload if isinstance(result.payload, dict) else function_args
        return payload, list(result.trace)
    except Exception as exc:
        logger.debug("tool_request middleware error: %s", exc)
        return function_args, []


def _run_agent_tool_execution_middleware(
    agent,
    *,
    function_name: str,
    function_args: dict,
    effective_task_id: str,
    tool_call_id: str,
    execute,
) -> tuple[Any, dict]:
    observed_args = function_args

    def _execute(next_args: dict) -> Any:
        nonlocal observed_args
        observed_args = next_args if isinstance(next_args, dict) else function_args
        return execute(observed_args)

    from janus_cli.middleware import run_tool_execution_middleware

    result = run_tool_execution_middleware(
        function_name,
        function_args,
        _execute,
        original_args=function_args,
        task_id=effective_task_id or "",
        session_id=getattr(agent, "session_id", "") or "",
        tool_call_id=tool_call_id or "",
        turn_id=getattr(agent, "_current_turn_id", "") or "",
        api_request_id=getattr(agent, "_current_api_request_id", "") or "",
    )
    return result, observed_args


def _record_turn_evidence(agent, function_name: str, function_args: dict, result: Any, is_error: bool) -> None:
    """Add a call that ran to the turn's evidence ledger (``agent.evidence``).

    Also remembers how a saved script ended. Call it with the tool's own
    result, before anything is appended to it.
    """
    record_script_run(agent, function_name, function_args, result)
    ledger = getattr(agent, "_turn_evidence", None)
    if ledger is None:
        return
    try:
        env = get_active_env(getattr(agent, "_current_task_id", None) or "") if function_name == "terminal" else None
        shell_cwd = getattr(env, "cwd", None)
        ledger.record(function_name, function_args, result, is_error=is_error,
                      shell_cwd=shell_cwd if isinstance(shell_cwd, str) else "")
    except Exception as exc:
        logger.debug("evidence ledger: could not record %s: %s", function_name, exc)


@dataclass
class _Call:
    """One tool call, with everything decided about it before it runs."""

    tool_call: Any
    name: str
    args: dict
    trace: list[dict[str, Any]]
    block_message: Optional[str] = None
    block_type: str = "plugin_block"
    guardrail: ToolGuardrailDecision | None = None
    # What a concurrent call answers when it may not run.
    refusal: Optional[str] = None

    @property
    def id(self) -> str:
        return getattr(self.tool_call, "id", "") or ""

    @property
    def blocked(self) -> bool:
        return self.block_message is not None or self.guardrail is not None


@dataclass
class _Outcome:
    """What one concurrent call returned."""

    result: Any
    duration: float
    is_error: bool
    blocked: bool = False


def _bind_progress(agent) -> None:
    """Route mid-call progress (MCP notifications/progress) to this agent.

    The binding follows worker threads via ``propagate_context_to_thread``.
    """
    try:
        from tools.tool_progress import bind_agent
        bind_agent(agent)
    except Exception:
        pass


def _unwrap_bridge(agent, function_name: str, function_args: dict) -> tuple[str, dict, Optional[str]]:
    """Peel open a Tool Search ``tool_call``: (name, args, why it is refused).

    Every downstream check (checkpointing, guardrails, plugin pre-tool-call
    hooks, the display/activity feed, the post-call callback) must see the
    underlying tool, not the bridge. This is the OpenClaw lesson: hooks must
    observe the real tool name.

    The original entry on ``tool_call.function`` is left untouched so the
    conversation transcript and the matching tool_call_id are preserved
    exactly as the model emitted them.

    Scope gate: the unwrap dispatches the underlying tool directly (bypassing
    the bridge branch in handle_function_call and its scope check), so the
    session's toolset scope is enforced HERE. A tool the session was not
    granted is rejected before any checkpoint, hook, or dispatch fires.
    """
    try:
        from tools import tool_search as _ts
        if function_name == _ts.TOOL_CALL_NAME:
            underlying, underlying_args, err = _ts.resolve_underlying_call(function_args)
            if not err and underlying:
                if underlying in _tool_search_scoped_names(agent):
                    return underlying, underlying_args, None
                return function_name, function_args, (
                    f"'{underlying}' is not available in this session. "
                    "Use tool_search to find tools you can call."
                )
    except Exception:
        pass
    return function_name, function_args, None


def _plugin_block_message(agent, call: _Call, effective_task_id: str) -> Optional[str]:
    try:
        from janus_cli.plugins import get_pre_tool_call_block_message
        return get_pre_tool_call_block_message(
            call.name,
            call.args,
            task_id=effective_task_id or "",
            session_id=getattr(agent, "session_id", "") or "",
            tool_call_id=call.id,
            turn_id=getattr(agent, "_current_turn_id", "") or "",
            api_request_id=getattr(agent, "_current_api_request_id", "") or "",
            middleware_trace=list(call.trace),
        )
    except Exception:
        return None


def _prepare_call(agent, tool_call, effective_task_id: str, *, log_bad_json: bool = False) -> _Call:
    """Parse one call and decide whether it may run.

    The decision comes before anything touches checkpoint state (dedup slot,
    real snapshots): a call that will not run must leave no trace there.
    """
    function_name = tool_call.function.name
    try:
        function_args = json.loads(tool_call.function.arguments)
    except json.JSONDecodeError as e:
        if log_bad_json:
            logger.warning(f"Unexpected JSON error after validation: {e}")
        function_args = {}
    if not isinstance(function_args, dict):
        function_args = {}

    function_name, function_args, scope_error = _unwrap_bridge(agent, function_name, function_args)
    function_args, trace = _apply_tool_request_middleware_for_agent(
        agent,
        function_name=function_name,
        function_args=function_args,
        effective_task_id=effective_task_id,
        tool_call_id=getattr(tool_call, "id", "") or "",
    )
    call = _Call(tool_call, function_name, function_args, trace)
    if scope_error is not None:
        call.block_message = scope_error
        call.block_type = "tool_scope_block"
        return call
    call.block_message = _plugin_block_message(agent, call, effective_task_id)
    if call.block_message is None:
        decision = agent._tool_guardrails.before_call(function_name, function_args)
        if not decision.allows_execution:
            call.guardrail = decision
    return call


def _emit_for(agent, call: _Call, effective_task_id: str, result: Any, **fields: Any) -> None:
    """Fire post_tool_call for ``call``."""
    _emit_terminal_post_tool_call(
        agent,
        function_name=call.name,
        function_args=call.args,
        result=result,
        effective_task_id=effective_task_id,
        tool_call_id=call.id,
        middleware_trace=list(call.trace),
        **fields,
    )


def _refuse(agent, call: _Call, effective_task_id: str, *, scope_error_as_json: bool = False) -> str:
    """The one tool result of a call that may not run, reported to the hooks."""
    if call.block_message is not None:
        result = json.dumps({"error": call.block_message}, ensure_ascii=False)
        error_type = call.block_type
        error_message = call.block_message
        if scope_error_as_json and error_type == "tool_scope_block":
            error_message = result
    else:
        result = agent._guardrail_block_result(call.guardrail)
        error_type = "guardrail_block"
        error_message = getattr(call.guardrail, "message", None) or "Tool blocked by guardrail policy"
    _emit_for(agent, call, effective_task_id, result,
              status="blocked", error_type=error_type, error_message=error_message)
    return result


def _checkpoint_before(agent, call: _Call) -> None:
    """Snapshot the working directory before a call that can change files.

    Never blocks the tool: a failed checkpoint is ignored.
    """
    # Checkpoint for file-mutating tools
    if call.name in {"write_file", "patch"} and agent._checkpoint_mgr.enabled:
        try:
            file_path = call.args.get("path", "")
            if file_path:
                work_dir = agent._checkpoint_mgr.get_working_dir_for_path(file_path)
                agent._checkpoint_mgr.ensure_checkpoint(work_dir, f"before {call.name}")
        except Exception:
            pass

    # Checkpoint before destructive terminal commands
    if call.name == "terminal" and agent._checkpoint_mgr.enabled:
        try:
            cmd = call.args.get("command", "")
            if _is_destructive_command(cmd):
                cwd = call.args.get("workdir") or os.getenv("TERMINAL_CWD", os.getcwd())
                agent._checkpoint_mgr.ensure_checkpoint(cwd, f"before terminal: {cmd[:60]}")
        except Exception:
            pass


def _print_call(agent, number: int, call: _Call) -> None:
    args_str = json.dumps(call.args, ensure_ascii=False)
    if agent.verbose_logging:
        print(f"  📞 Tool {number}: {call.name}({list(call.args.keys())})")
        print(agent._wrap_verbose("Args: ", json.dumps(call.args, indent=2, ensure_ascii=False)))
    else:
        print(f"  📞 Tool {number}: {call.name}({list(call.args.keys())}) - {_shortened(agent, args_str)}")


def _shortened(agent, text: str) -> str:
    return text[:agent.log_prefix_chars] + "..." if len(text) > agent.log_prefix_chars else text


def _report_progress_started(agent, call: _Call) -> None:
    if agent.tool_progress_callback:
        try:
            preview = _build_tool_preview(call.name, call.args)
            agent.tool_progress_callback("tool.started", call.name, preview, call.args)
        except Exception as cb_err:
            logging.debug(f"Tool progress callback error: {cb_err}")


def _report_start(agent, call: _Call) -> None:
    if agent.tool_start_callback:
        try:
            agent.tool_start_callback(call.tool_call.id, call.name, call.args)
        except Exception as cb_err:
            logging.debug(f"Tool start callback error: {cb_err}")


def _report_complete(agent, call: _Call, result: Any) -> None:
    if agent.tool_complete_callback:
        try:
            agent.tool_complete_callback(call.tool_call.id, call.name, call.args, result)
        except Exception as cb_err:
            logging.debug(f"Tool complete callback error: {cb_err}")


def _observe(agent, call: _Call, result: Any, is_error: bool) -> Any:
    """Note a call that ran in the evidence ledger and the guardrails."""
    _record_turn_evidence(agent, call.name, call.args, result, is_error)
    return agent._append_guardrail_observation(call.name, call.args, result, failed=is_error)


def _record_outcome(agent, call: _Call, result: Any, duration: float, is_error: bool) -> None:
    """Tell the turn-end verifier and the progress feed how a call ended.

    Only for calls that ran: a blocked call counts as neither a failure nor a
    success. Both execution paths must come here, so that the footer reflects
    every tool call in the turn.
    """
    try:
        agent._record_file_mutation_result(call.name, call.args, result, is_error)
    except Exception as _ver_err:
        logging.debug("file-mutation verifier record failed: %s", _ver_err)

    if agent.tool_progress_callback:
        try:
            agent.tool_progress_callback(
                "tool.completed", call.name, None, None,
                duration=duration, is_error=is_error,
                result=result,
            )
        except Exception as cb_err:
            logging.debug(f"Tool progress callback error: {cb_err}")


def _append_result(agent, call: _Call, result: Any, messages: list, effective_task_id: str) -> Any:
    """Add the tool message to the conversation; returns the result as added."""
    result = maybe_persist_tool_result(
        content=result,
        tool_name=call.name,
        tool_use_id=call.tool_call.id,
        env=get_active_env(effective_task_id),
    ) if not _is_multimodal_tool_result(result) else result

    # Discover subdirectory context files from tool arguments
    subdir_hints = agent._subdirectory_hints.check_tool_call(call.name, call.args)
    subdir_hints = (subdir_hints or "") + script_note(agent, call.name, call.args)
    if subdir_hints:
        if _is_multimodal_tool_result(result):
            # Append the hint to the text summary part so the model
            # still sees it; don't touch the image blocks.
            _append_subdir_hint_to_multimodal(result, subdir_hints)
        else:
            result += subdir_hints

    # Unwrap _multimodal dicts to an OpenAI-style content list so any
    # vision-capable provider receives [{type:text},{type:image_url}]
    # rather than a raw Python dict.  The Anthropic adapter already
    # accepts content lists; vision-capable OpenAI-compatible servers
    # (mlx-vlm, GPT-4o, …) accept image_url in tool messages natively.
    # Text-only servers get a string-safe fallback here so a rejected
    # image tool result never poisons canonical session history.
    # String results pass through unchanged.
    content = agent._tool_result_content_for_active_model(call.name, result)
    messages.append(make_tool_result_message(call.name, content, call.tool_call.id))

    # ── Per-tool /steer drain ───────────────────────────────────
    # Drain pending steer BETWEEN individual results so the injection
    # lands as soon as a tool finishes — not after the entire batch.
    # The model sees it on the next API iteration.
    agent._apply_pending_steer_to_tool_results(messages, 1)
    return result


def _finish_batch(agent, messages: list, num_tools: int, effective_task_id: str) -> None:
    """Apply the turn's result budget, then any steer text still waiting."""
    if num_tools <= 0:
        return
    enforce_turn_budget(messages[-num_tools:], env=get_active_env(effective_task_id))
    # Append any pending user steer text to the last tool result so the
    # agent sees it on its next iteration. Runs AFTER budget enforcement
    # so the steer marker is never truncated. See steer() for details.
    agent._apply_pending_steer_to_tool_results(messages, num_tools)


def _start_spinner(agent, label: str) -> KawaiiSpinner:
    face = random.choice(KawaiiSpinner.get_waiting_faces())
    spinner = KawaiiSpinner(compose_spinner_message(face, label), spinner_type='dots', print_fn=agent._print_fn)
    spinner.start()
    return spinner


# ── Concurrent execution ─────────────────────────────────────────────


def _watch_worker(agent) -> int | None:
    """Prepare this worker thread for a tool; returns its id."""
    # Register this worker tid so the agent can fan out an interrupt
    # to it — see AIAgent.interrupt().  Must happen first thing, and
    # must be paired with _release_worker in a finally block.
    tid = threading.current_thread().ident
    with agent._tool_worker_threads_lock:
        agent._tool_worker_threads.add(tid)
    # Race: if the agent was interrupted between fan-out (which
    # snapshotted an empty/earlier set) and our registration, apply
    # the interrupt to our own tid now so is_interrupted() inside
    # the tool returns True on the next poll.
    if agent._interrupt_requested:
        try:
            _ra()._set_interrupt(True, tid)
        except Exception:
            pass
    # Set the activity callback on THIS worker thread so
    # _wait_for_process (terminal commands) can fire heartbeats.
    # The callback is thread-local; the main thread's callback
    # is invisible to worker threads.
    _share_activity(agent)
    return tid


def _release_worker(agent, tid: int | None) -> None:
    """Tear down worker-tid tracking.

    Clears any interrupt bit we may have set so the next task scheduled onto
    this recycled tid starts with a clean slate.  Callers MUST do this in a
    finally block because BaseException subclasses (CancelledError,
    KeyboardInterrupt) bypass ``except Exception`` and would otherwise leak
    the tid into _interrupted_threads, poisoning the recycled thread.
    """
    with agent._tool_worker_threads_lock:
        agent._tool_worker_threads.discard(tid)
    try:
        _ra()._set_interrupt(False, tid)
    except Exception:
        pass


def _share_activity(agent) -> None:
    """Let long-running tools on this thread (terminal commands, etc.) report
    activity, so the gateway's inactivity monitor doesn't kill the agent."""
    try:
        from tools.environments.base import set_activity_callback
        set_activity_callback(agent._touch_activity)
    except Exception:
        pass


def _run_tool(agent, call: _Call, index: int, outcomes: list, messages: list, effective_task_id: str) -> None:
    """Run one call on a worker thread and leave its outcome at ``index``.

    Approval/sudo callbacks (thread-local) and the agent turn's ContextVars
    are propagated by propagate_context_to_thread() at the submit site
    (GHSA-qg5c-hvr5-hjgr, #13617).
    """
    tid = _watch_worker(agent)
    start = time.time()
    try:
        try:
            result = agent._invoke_tool(
                call.name,
                call.args,
                effective_task_id,
                call.tool_call.id,
                messages=messages,
                pre_tool_block_checked=True,
                skip_tool_request_middleware=True,
                tool_request_middleware_trace=list(call.trace),
            )
        except KeyboardInterrupt:
            try:
                agent.interrupt("keyboard interrupt")
            except Exception:
                pass
            result = _cancel_call(agent, call, effective_task_id, start)
            duration = time.time() - start
            logger.info("tool %s cancelled (%.2fs)", call.name, duration)
            outcomes[index] = _Outcome(result, duration, is_error=True)
            return
        except Exception as tool_error:
            result = f"Error executing tool '{call.name}': {tool_error}"
            logger.error("_invoke_tool raised for %s: %s", call.name, tool_error, exc_info=True)
        duration = time.time() - start
        is_error, _ = _detect_tool_failure(call.name, result)
        if is_error:
            logger.info("tool %s failed (%.2fs): %s", call.name, duration, result[:200])
        else:
            logger.info("tool %s completed (%.2fs, %d chars)", call.name, duration, len(result))
        outcomes[index] = _Outcome(result, duration, is_error)
    finally:
        _release_worker(agent, tid)


def _cancel_call(agent, call: _Call, effective_task_id: str, start_time: float) -> str:
    return _emit_cancelled_terminal_post_tool_call(
        agent,
        function_name=call.name,
        function_args=call.args,
        effective_task_id=effective_task_id,
        tool_call_id=call.id,
        start_time=start_time,
        middleware_trace=list(call.trace),
    )


def _wait_for_workers(agent, futures: list, names: list[str]) -> None:
    """Wait until every worker is done, or the user interrupts.

    Sends periodic heartbeats so the gateway's inactivity monitor doesn't
    kill us during long concurrent tool batches. ``names`` are the tools the
    futures run, in the same order.
    """
    start = time.time()
    while True:
        _, not_done = concurrent.futures.wait(futures, timeout=5.0)
        if not not_done:
            return

        # Check for interrupt — the per-thread interrupt signal
        # already causes individual tools (terminal, execute_code)
        # to abort, but tools without interrupt checks (web_search,
        # read_file) will run to completion. Cancel any futures
        # that haven't started yet so we don't block on them.
        if agent._interrupt_requested:
            agent._vprint(
                f"{agent.log_prefix}⚡ Interrupt: cancelling "
                f"{len(not_done)} pending concurrent tool(s)",
                force=True,
            )
            for f in not_done:
                f.cancel()
            # Give already-running tools a moment to notice the
            # per-thread interrupt signal and exit gracefully.
            concurrent.futures.wait(not_done, timeout=3.0)
            return

        elapsed = int(time.time() - start)
        # Heartbeat every ~30s (6 × 5s poll intervals)
        if elapsed > 0 and elapsed % 30 < 6:
            still_running = [names[futures.index(f)] for f in not_done]
            agent._touch_activity(
                f"concurrent tools running ({elapsed}s, "
                f"{len(not_done)} remaining: {', '.join(still_running[:3])})"
            )


def _run_concurrently(agent, calls: list[_Call], messages: list, effective_task_id: str) -> list[_Outcome | None]:
    """Run every call that may run. An outcome stays None if its thread gave none."""
    outcomes: list[_Outcome | None] = [
        None if call.refusal is None else _Outcome(call.refusal, 0.0, is_error=True, blocked=True)
        for call in calls
    ]
    # Start spinner for CLI mode (skip when TUI handles tool progress)
    spinner = None
    if agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
        spinner = _start_spinner(agent, f"running {len(calls)} tools concurrently")
    try:
        runnable = [(i, call) for i, call in enumerate(calls) if call.refusal is None]
        if runnable:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(runnable), _MAX_TOOL_WORKERS)) as executor:
                # Propagate the agent turn's ContextVars (e.g.
                # _approval_session_key) AND thread-local approval/sudo
                # callbacks into the worker thread; clears callbacks on exit.
                futures = [
                    executor.submit(
                        propagate_context_to_thread(_run_tool),
                        agent, call, i, outcomes, messages, effective_task_id,
                    )
                    for i, call in runnable
                ]
                _wait_for_workers(agent, futures, [call.name for _, call in runnable])
    finally:
        if spinner:
            # Build a summary message for the spinner stop
            finished = [o for o in outcomes if o is not None]
            total = sum(o.duration for o in finished)
            spinner.stop(f"⚡ {len(finished)}/{len(calls)} tools completed in {total:.1f}s total")
    return outcomes


def _missing_result(agent, call: _Call, effective_task_id: str) -> str:
    """The answer for a call that was cancelled or whose thread didn't return."""
    if agent._interrupt_requested:
        result = f"[Tool execution cancelled — {call.name} was skipped due to user interrupt]"
        _emit_for(agent, call, effective_task_id, result, status="cancelled",
                  error_type="keyboard_interrupt", error_message="Tool execution cancelled by user interrupt")
    else:
        result = f"Error executing tool '{call.name}': thread did not return a result"
        _emit_for(agent, call, effective_task_id, result, status="error",
                  error_type="thread_missing_result", error_message=result)
    return result


def _collect_outcome(
    agent, number: int, call: _Call, outcome: _Outcome | None, messages: list, effective_task_id: str,
) -> None:
    """Show one concurrent call's outcome and add it to the conversation."""
    if outcome is None:
        blocked = False
        duration = 0.0
        result = _missing_result(agent, call, effective_task_id)
    else:
        blocked = outcome.blocked
        duration = outcome.duration
        result = outcome.result
        if not blocked:
            result = _observe(agent, call, result, outcome.is_error)
        if outcome.is_error:
            logger.warning("Tool %s returned error (%.2fs): %s", call.name, duration,
                           _multimodal_text_summary(result)[:200])
        if not blocked:
            _record_outcome(agent, call, result, duration, outcome.is_error)
        if agent.verbose_logging:
            logging.debug(f"Tool {call.name} completed in {duration:.2f}s")
            logging.debug(f"Tool result ({len(result)} chars): {result}")

    # Print cute message per tool
    if agent._should_emit_quiet_tool_messages():
        cute_msg = _get_cute_tool_message_impl(call.name, call.args, duration, result=result)
        agent._safe_print(f"  {cute_msg}")
    elif not agent.quiet_mode:
        _print_result(agent, number, duration, _multimodal_text_summary(result))

    agent._current_tool = None
    agent._touch_activity(f"tool completed: {call.name} ({duration:.1f}s)")

    if not blocked:
        _report_complete(agent, call, result)
    _append_result(agent, call, result, messages, effective_task_id)


def _print_result(agent, number: int, duration: float, result: Any) -> None:
    if agent.verbose_logging:
        print(f"  ✅ Tool {number} completed in {duration:.2f}s")
        print(agent._wrap_verbose("Result: ", result))
    else:
        text = result if isinstance(result, str) else str(result)
        print(f"  ✅ Tool {number} completed in {duration:.2f}s - {_shortened(agent, text)}")


def execute_tool_calls_concurrent(agent, assistant_message, messages: list, effective_task_id: str, api_call_count: int = 0) -> None:
    """Execute multiple tool calls concurrently using a thread pool.

    Results are collected in the original tool-call order and appended to
    messages so the API sees them in the expected sequence.
    """
    _bind_progress(agent)
    tool_calls = assistant_message.tool_calls
    num_tools = len(tool_calls)

    # ── Pre-flight: interrupt check ──────────────────────────────────
    if agent._interrupt_requested:
        print(f"{agent.log_prefix}⚡ Interrupt: skipping {num_tools} tool call(s)")
        for tc in tool_calls:
            messages.append(make_tool_result_message(
                tc.function.name,
                f"[Tool execution cancelled — {tc.function.name} was skipped due to user interrupt]",
                tc.id,
            ))
        return

    # ── Parse args + pre-execution bookkeeping ───────────────────────
    calls: list[_Call] = []
    for tool_call in tool_calls:
        _reset_nudge_counter(agent, tool_call.function.name)
        call = _prepare_call(agent, tool_call, effective_task_id)
        if call.blocked:
            call.refusal = _refuse(agent, call, effective_task_id, scope_error_as_json=True)
        else:
            _checkpoint_before(agent, call)
        calls.append(call)

    # ── Logging / callbacks ──────────────────────────────────────────
    tool_names_str = ", ".join(call.name for call in calls)
    if not agent.quiet_mode:
        print(f"  ⚡ Concurrent: {num_tools} tool calls — {tool_names_str}")
        for number, call in enumerate(calls, 1):
            _print_call(agent, number, call)

    runnable = [call for call in calls if call.refusal is None]
    for call in runnable:
        _report_progress_started(agent, call)
    for call in runnable:
        _report_start(agent, call)

    # Touch activity before launching workers so the gateway knows
    # we're executing tools (not stuck).
    agent._current_tool = tool_names_str
    agent._touch_activity(f"executing {num_tools} tools concurrently: {tool_names_str}")

    outcomes = _run_concurrently(agent, calls, messages, effective_task_id)
    for number, (call, outcome) in enumerate(zip(calls, outcomes), 1):
        _collect_outcome(agent, number, call, outcome, messages, effective_task_id)

    _finish_batch(agent, messages, num_tools, effective_task_id)


def _reset_nudge_counter(agent, function_name: str) -> None:
    if function_name == "memory":
        agent._turns_since_memory = 0
    elif function_name == "skill_manage":
        agent._iters_since_skill = 0


# ── Sequential execution ─────────────────────────────────────────────


def _run_todo(agent, next_args: dict) -> Any:
    from tools.todo_tool import todo_tool as _todo_tool
    return _todo_tool(
        todos=next_args.get("todos"),
        merge=next_args.get("merge", False),
        store=agent._todo_store,
    )


def _run_session_search(agent, next_args: dict) -> Any:
    session_db = agent._get_session_db_for_recall()
    if not session_db:
        from janus_state import format_session_db_unavailable
        return json.dumps({"success": False, "error": format_session_db_unavailable()})
    from tools.session_search_tool import session_search as _session_search
    return _session_search(
        query=next_args.get("query", ""),
        role_filter=next_args.get("role_filter"),
        limit=next_args.get("limit", 3),
        session_id=next_args.get("session_id"),
        around_message_id=next_args.get("around_message_id"),
        window=next_args.get("window", 5),
        sort=next_args.get("sort"),
        db=session_db,
        current_session_id=agent.session_id,
    )


def _run_clarify(agent, next_args: dict) -> Any:
    from tools.clarify_tool import clarify_tool as _clarify_tool
    return _clarify_tool(
        question=next_args.get("question", ""),
        choices=next_args.get("choices"),
        callback=agent.clarify_callback,
        questions=next_args.get("questions"),
    )


def _run_memory(agent, next_args: dict, call: _Call, messages: list, effective_task_id: str) -> Any:
    target = next_args.get("target", "memory")
    from tools.memory_tool import memory_tool as _memory_tool
    from agent.memory_provenance import provenance_context, turn_has_untrusted
    with provenance_context(
        "agent", session_id=getattr(agent, "session_id", None),
        untrusted=turn_has_untrusted(messages),
    ):
        result = _memory_tool(
            action=next_args.get("action"),
            target=target,
            content=next_args.get("content"),
            old_text=next_args.get("old_text"),
            store=agent._memory_store,
        )
    # Bridge: notify external memory provider of built-in memory writes
    if agent._memory_manager and next_args.get("action") in {"add", "replace"}:
        try:
            agent._memory_manager.on_memory_write(
                next_args.get("action", ""),
                target,
                next_args.get("content", ""),
                metadata=agent._build_memory_write_metadata(
                    task_id=effective_task_id,
                    tool_call_id=getattr(call.tool_call, "id", None),
                ),
            )
        except Exception:
            pass
    return result


def _run_with_middleware(agent, call: _Call, effective_task_id: str, execute: Callable[[dict], Any]) -> Any:
    """Run a tool the executor handles itself; ``call.args`` become what it ran with."""
    result, call.args = _run_agent_tool_execution_middleware(
        agent,
        function_name=call.name,
        function_args=call.args,
        effective_task_id=effective_task_id,
        tool_call_id=call.id,
        execute=execute,
    )
    return result


def _show_finished(agent, call: _Call, spinner: KawaiiSpinner | None, duration: float, result: Any) -> None:
    """Replace the spinner with the tool's one-line summary, or print it."""
    cute_msg = _get_cute_tool_message_impl(call.name, call.args, duration, result=result)
    if spinner:
        spinner.stop(cute_msg)
    elif agent._should_emit_quiet_tool_messages():
        agent._vprint(f"  {cute_msg}")


def _call_spinner(agent, call: _Call) -> KawaiiSpinner:
    emoji = _get_tool_emoji(call.name)
    preview = _build_tool_preview(call.name, call.args) or call.name
    return _start_spinner(agent, f"{emoji} {preview}")


def _run_agent_tool(
    agent, call: _Call, effective_task_id: str, start: float, execute: Callable[[dict], Any],
) -> tuple[Any, float]:
    """todo, session_search, memory and clarify: no spinner, errors go up."""
    result = _run_with_middleware(agent, call, effective_task_id, execute)
    duration = time.time() - start
    if agent._should_emit_quiet_tool_messages():
        agent._vprint(f"  {_get_cute_tool_message_impl(call.name, call.args, duration, result=result)}")
    return result, duration


def _run_delegate(agent, call: _Call, effective_task_id: str, start: float) -> tuple[Any, float]:
    tasks_arg = call.args.get("tasks")
    if tasks_arg and isinstance(tasks_arg, list):
        label = f"🔀 delegating {len(tasks_arg)} tasks · (/agents to monitor)"
    else:
        goal_preview = (call.args.get("goal") or "")[:30]
        label = (
            f"🔀 {goal_preview} · (/agents to monitor)"
            if goal_preview
            else "🔀 delegating · (/agents to monitor)"
        )
    spinner = None
    if agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
        spinner = _start_spinner(agent, label)
    agent._delegate_spinner = spinner
    result = None
    try:
        result = _run_with_middleware(agent, call, effective_task_id, agent._dispatch_delegate_task)
    finally:
        agent._delegate_spinner = None
        duration = time.time() - start
        _show_finished(agent, call, spinner, duration, result)
    return result, duration


def _run_outside_registry(
    agent, call: _Call, effective_task_id: str, start: float, spinner: KawaiiSpinner | None,
    execute: Callable[[dict], Any], *, kind: str, handler: str,
) -> tuple[Any, float]:
    """Context engine and memory provider tools: a failure becomes the result."""
    shown = None
    try:
        result = shown = _run_with_middleware(agent, call, effective_task_id, execute)
    except Exception as tool_error:
        result = json.dumps({"error": f"{kind} tool '{call.name}' failed: {tool_error}"})
        logger.error("%s.handle_tool_call raised for %s: %s", handler, call.name, tool_error, exc_info=True)
    finally:
        duration = time.time() - start
        _show_finished(agent, call, spinner, duration, shown)
    return result, duration


def _run_registry_tool(agent, call: _Call, effective_task_id: str, start: float) -> tuple[Any, float]:
    """Every other tool. Only quiet mode shows a spinner and a summary."""
    quiet = agent.quiet_mode
    spinner = None
    if quiet and agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
        spinner = _call_spinner(agent, call)
    shown = None
    try:
        result = shown = _ra().handle_function_call(
            call.name, call.args, effective_task_id,
            tool_call_id=call.tool_call.id,
            session_id=agent.session_id or "",
            turn_id=getattr(agent, "_current_turn_id", "") or "",
            api_request_id=getattr(agent, "_current_api_request_id", "") or "",
            enabled_tools=session_tool_names(agent),
            skip_pre_tool_call_hook=True,
            skip_tool_request_middleware=True,
            enabled_toolsets=getattr(agent, "enabled_toolsets", None),
            disabled_toolsets=getattr(agent, "disabled_toolsets", None),
            tool_request_middleware_trace=list(call.trace),
        )
    except KeyboardInterrupt:
        shown = _cancel_call(agent, call, effective_task_id, start)
        try:
            agent.interrupt("keyboard interrupt")
        except Exception:
            pass
        raise
    except Exception as tool_error:
        result = f"Error executing tool '{call.name}': {tool_error}"
        logger.error("handle_function_call raised for %s: %s", call.name, tool_error, exc_info=True)
    finally:
        duration = time.time() - start
        if quiet:
            _show_finished(agent, call, spinner, duration, shown)
    return result, duration


def _dispatch(agent, call: _Call, messages: list, effective_task_id: str, start: float) -> tuple[Any, float]:
    """Run one call where it belongs: (result, seconds)."""
    if call.name == "memory":
        return _run_agent_tool(agent, call, effective_task_id, start,
                               lambda args: _run_memory(agent, args, call, messages, effective_task_id))
    run = {"todo": _run_todo, "session_search": _run_session_search, "clarify": _run_clarify}.get(call.name)
    if run is not None:
        return _run_agent_tool(agent, call, effective_task_id, start, lambda args: run(agent, args))
    if call.name == "delegate_task":
        return _run_delegate(agent, call, effective_task_id, start)

    if agent._context_engine_tool_names and call.name in agent._context_engine_tool_names:
        # Context engine tools (lcm_grep, lcm_describe, lcm_expand, etc.)
        spinner = _call_spinner(agent, call) if agent._should_emit_quiet_tool_messages() else None
        return _run_outside_registry(
            agent, call, effective_task_id, start, spinner,
            lambda args: agent.context_compressor.handle_tool_call(call.name, args, messages=messages),
            kind="Context engine", handler="context_engine",
        )
    if agent._memory_manager and agent._memory_manager.has_tool(call.name):
        # Memory provider tools (hindsight_retain, honcho_search, etc.)
        # These are not in the tool registry — route through MemoryManager.
        spinner = None
        if agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
            spinner = _call_spinner(agent, call)
        return _run_outside_registry(
            agent, call, effective_task_id, start, spinner,
            lambda args: agent._memory_manager.handle_tool_call(call.name, args),
            kind="Memory", handler="memory_manager",
        )
    return _run_registry_tool(agent, call, effective_task_id, start)


def _announce(agent, number: int, call: _Call) -> None:
    """Counters, output, callbacks and checkpoints before a sequential call.

    A blocked call is printed and otherwise leaves everything alone.
    """
    if not call.blocked:
        # Reset nudge counters when the relevant tool is actually used
        _reset_nudge_counter(agent, call.name)
    if not agent.quiet_mode:
        _print_call(agent, number, call)
    if call.blocked:
        return
    agent._current_tool = call.name
    agent._touch_activity(f"executing tool: {call.name}")
    _share_activity(agent)
    _report_progress_started(agent, call)
    _report_start(agent, call)
    _checkpoint_before(agent, call)


def _run_in_sequence(agent, number: int, tool_call, messages: list, effective_task_id: str) -> None:
    """Run one call and add its result to the conversation."""
    call = _prepare_call(agent, tool_call, effective_task_id, log_bad_json=True)
    blocked = call.blocked
    _announce(agent, number, call)

    start = time.time()
    if blocked:
        result, duration = _refuse(agent, call, effective_task_id), 0.0
    else:
        result, duration = _dispatch(agent, call, messages, effective_task_id, start)
    # A multimodal result is a dict (_multimodal=True), not sliceable as string
    result_len = len(result) if isinstance(result, str) else len(str(result))

    # Log tool errors to the persistent error log so [error] tags
    # in the UI always have a corresponding detailed entry on disk.
    is_error, _ = _detect_tool_failure(call.name, result)
    if not blocked:
        # The agent-runtime tools (todo, session_search, memory,
        # context-engine, memory-manager, clarify, delegate_task) are
        # dispatched inline — they never reach handle_function_call, so the
        # executor is the one that has to fire post_tool_call. For
        # registry-dispatched tools handle_function_call already fires it.
        from agent.agent_runtime_helpers import agent_runtime_owns_post_tool_hook
        if agent_runtime_owns_post_tool_hook(agent, call.name):
            _emit_for(agent, call, effective_task_id, result, duration_ms=int(duration * 1000))
        result = _observe(agent, call, result, is_error)
    if is_error:
        preview = result if agent.verbose_logging or len(result) <= 200 else result[:200]
        logger.warning("Tool %s returned error (%.2fs): %s", call.name, duration, preview)
    else:
        logger.info("tool %s completed (%.2fs, %d chars)", call.name, duration, result_len)
    if not blocked:
        _record_outcome(agent, call, result, duration, is_error)

    agent._current_tool = None
    agent._touch_activity(f"tool completed: {call.name} ({duration:.1f}s)")

    if agent.verbose_logging:
        logging.debug(f"Tool {call.name} completed in {duration:.2f}s")
        _log_result = _multimodal_text_summary(result)
        logging.debug(f"Tool result ({len(_log_result)} chars): {_log_result}")

    if not blocked:
        _report_complete(agent, call, result)
    result = _append_result(agent, call, result, messages, effective_task_id)
    if not agent.quiet_mode:
        _print_result(agent, number, duration, result)


def execute_tool_calls_sequential(agent, assistant_message, messages: list, effective_task_id: str, api_call_count: int = 0) -> None:
    """Execute tool calls sequentially (original behavior). Used for single calls or interactive tools."""
    _bind_progress(agent)
    tool_calls = assistant_message.tool_calls
    for i, tool_call in enumerate(tool_calls, 1):
        # SAFETY: check interrupt BEFORE starting each tool.
        # If the user sent "stop" during a previous tool's execution,
        # do NOT start any more tools -- skip them all immediately.
        if agent._interrupt_requested:
            remaining_calls = tool_calls[i-1:]
            agent._vprint(f"{agent.log_prefix}⚡ Interrupt: skipping {len(remaining_calls)} tool call(s)", force=True)
            for skipped_tc in remaining_calls:
                skipped_name = skipped_tc.function.name
                messages.append({
                    "role": "tool",
                    "name": skipped_name,
                    "content": f"[Tool execution cancelled — {skipped_name} was skipped due to user interrupt]",
                    "tool_call_id": skipped_tc.id,
                })
            break

        _run_in_sequence(agent, i, tool_call, messages, effective_task_id)

        if agent._interrupt_requested and i < len(tool_calls):
            agent._vprint(f"{agent.log_prefix}⚡ Interrupt: skipping {len(tool_calls) - i} remaining tool call(s)", force=True)
            for skipped_tc in tool_calls[i:]:
                skipped_name = skipped_tc.function.name
                messages.append(make_tool_result_message(
                    skipped_name,
                    f"[Tool execution skipped — {skipped_name} was not started. User sent a new message]",
                    skipped_tc.id,
                ))
            break

        if agent.tool_delay > 0 and i < len(tool_calls):
            time.sleep(agent.tool_delay)

    _finish_batch(agent, messages, len(tool_calls), effective_task_id)


__all__ = [
    "execute_tool_calls_concurrent",
    "execute_tool_calls_sequential",
]
