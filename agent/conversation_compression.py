"""Context compression — extract the AIAgent methods that drive summarisation.

Three concerns live here:

* :func:`check_compression_model_feasibility` — startup probe of the
  configured auxiliary compression model.  Warns when the aux context
  window can't fit the main model's compression threshold; auto-lowers
  the session threshold when possible; hard-rejects auxes below
  ``MINIMUM_CONTEXT_LENGTH``.

* :func:`replay_compression_warning` — re-emit a stored warning through
  the gateway ``status_callback`` once it's wired up (the callback is
  set after :class:`AIAgent` construction).

* :func:`compress_context` — the actual compression call.  Runs the
  configured compressor, splits the SQLite session, rotates the
  session_id, notifies plugin context engines / memory providers, and
  returns the compressed message list and freshly-built system prompt.

* :func:`try_shrink_image_parts_in_messages` — image-too-large recovery
  helper that re-encodes ``data:image/...;base64,...`` parts at a smaller
  size so retries can fit under provider ceilings (Anthropic's 5 MB).

``run_agent`` keeps thin wrappers for each so existing call sites
(``self._compress_context(...)``) keep working.  Tests that exercise
these paths see no behavioural change.
"""

from __future__ import annotations

import logging
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Tuple

from agent.model_metadata import estimate_request_tokens_rough

logger = logging.getLogger(__name__)


def _compression_lock_holder(agent: Any) -> str:
    """Build a unique holder id for the lock: pid:tid:agent-instance:uuid.

    The pid+tid prefix lets ops tell crashed/abandoned holders apart from
    live ones (expiry-based recovery uses the timestamp, but ``holder``
    is what shows up in diagnostics + log lines). The agent instance id
    and a per-acquire uuid disambiguate two co-resident agents on the
    same thread (background_review forks run on a worker thread, but
    on machines where compression itself dispatches to a thread pool
    we want each acquire to be unique).
    """
    import threading
    return (
        f"pid={os.getpid()}"
        f":tid={threading.get_ident()}"
        f":agent={id(agent):x}"
        f":nonce={uuid.uuid4().hex[:8]}"
    )


def check_compression_model_feasibility(agent: Any) -> None:
    """Warn at session start if the auxiliary compression model's context
    window is smaller than the main model's compression threshold.

    When the auxiliary model cannot fit the content that needs summarising,
    compression will either fail outright (the LLM call errors) or produce
    a severely truncated summary.

    Called during ``AIAgent.__init__`` so CLI users see the warning
    immediately (via ``_vprint``).  The gateway sets ``status_callback``
    *after* construction, so :func:`replay_compression_warning` re-sends
    the stored warning through the callback on the first
    ``run_conversation()`` call.
    """
    if not agent.compression_enabled:
        return
    try:
        from agent.auxiliary_client import (
            _resolve_task_provider_model,
            get_text_auxiliary_client,
        )
        from agent.model_metadata import (
            MINIMUM_CONTEXT_LENGTH,
            get_model_context_length,
        )

        client, aux_model = get_text_auxiliary_client(
            "compression",
            main_runtime=agent._current_main_runtime(),
        )
        # Best-effort aux provider label for the warning message. The
        # configured provider may be "auto", in which case we fall back
        # to the client's base_url hostname so the user can still tell
        # where the compression model is actually being called.
        try:
            _aux_cfg_provider, _, _, _, _ = _resolve_task_provider_model("compression")
        except Exception:
            _aux_cfg_provider = ""
        if client is None or not aux_model:
            if _aux_cfg_provider and _aux_cfg_provider != "auto":
                msg = (
                    "⚠ Configured auxiliary compression provider "
                    f"'{_aux_cfg_provider}' is unavailable — context "
                    "compression will drop middle turns without a summary. "
                    "Check auxiliary.compression in config.yaml and "
                    "reauthenticate that provider."
                )
            else:
                msg = (
                    "⚠ No auxiliary LLM provider configured — context "
                    "compression will drop middle turns without a summary. "
                    "Run `janus setup` or set OPENROUTER_API_KEY."
                )
            agent._compression_warning = msg
            agent._emit_status(msg)
            logger.warning(
                "No auxiliary LLM provider for compression — "
                "summaries will be unavailable."
            )
            return

        aux_base_url = str(getattr(client, "base_url", ""))
        # ``client.api_key`` may be a callable (Azure Foundry Entra ID
        # bearer provider). The context-length resolver chain expects a
        # string, but it only needs a key for live catalogue probes
        # (provider model lists). For Entra clients the model-metadata
        # chain still resolves via models.dev + hardcoded family
        # fallbacks, which don't require auth — pass empty string rather
        # than minting a bearer JWT just to look up a context length.
        _raw_aux_key = getattr(client, "api_key", "")
        aux_api_key = "" if (callable(_raw_aux_key) and not isinstance(_raw_aux_key, str)) else str(_raw_aux_key or "")

        aux_context = get_model_context_length(
            aux_model,
            base_url=aux_base_url,
            api_key=aux_api_key,
            config_context_length=getattr(agent, "_aux_compression_context_length_config", None),
            # Each model must be resolved with its own provider so that
            # provider-specific paths (e.g. Bedrock static table, OpenRouter API)
            # are invoked for the correct client, not inherited from the main model.
            provider=(_aux_cfg_provider if _aux_cfg_provider and _aux_cfg_provider != "auto" else getattr(agent, "provider", "")),
            custom_providers=agent._custom_providers,
        )

        # Hard floor: the auxiliary compression model must have at least
        # MINIMUM_CONTEXT_LENGTH (64K) tokens of context.  The main model
        # is already required to meet this floor (checked earlier in
        # __init__), so the compression model must too — otherwise it
        # cannot summarise a full threshold-sized window of main-model
        # content.  Mirrors the main-model rejection pattern.
        if aux_context and aux_context < MINIMUM_CONTEXT_LENGTH:
            raise ValueError(
                f"Auxiliary compression model {aux_model} has a context "
                f"window of {aux_context:,} tokens, which is below the "
                f"minimum {MINIMUM_CONTEXT_LENGTH:,} required by Janus "
                f"Agent.  Choose a compression model with at least "
                f"{MINIMUM_CONTEXT_LENGTH // 1000}K context (set "
                f"auxiliary.compression.model in config.yaml), or set "
                f"auxiliary.compression.context_length to override the "
                f"detected value if it is wrong."
            )

        threshold = agent.context_compressor.threshold_tokens
        if aux_context < threshold:
            # Auto-correct: lower the live session threshold so
            # compression actually works this session.  The hard floor
            # above guarantees aux_context >= MINIMUM_CONTEXT_LENGTH,
            # so the new threshold is always >= 64K.
            #
            # The compression summariser sends a single user-role
            # prompt (no system prompt, no tools) to the aux model, so
            # new_threshold == aux_context is safe: the request is
            # the raw messages plus a small summarisation instruction.
            old_threshold = threshold
            new_threshold = aux_context
            agent.context_compressor.threshold_tokens = new_threshold
            # Keep threshold_percent in sync so future main-model
            # context_length changes (update_model) re-derive from a
            # sensible number rather than the original too-high value.
            main_ctx = agent.context_compressor.context_length
            if main_ctx:
                agent.context_compressor.threshold_percent = (
                    new_threshold / main_ctx
                )
            safe_pct = int((aux_context / main_ctx) * 100) if main_ctx else 50
            # Build human-readable "model (provider)" labels for both
            # the main model and the compression model so users can
            # tell at a glance which provider each side is actually
            # using. When the configured provider is empty or "auto",
            # fall back to the client's base_url hostname.
            _main_model = getattr(agent, "model", "") or "?"
            _main_provider = getattr(agent, "provider", "") or ""
            _aux_provider_label = (
                _aux_cfg_provider
                if _aux_cfg_provider and _aux_cfg_provider != "auto"
                else ""
            )
            if not _aux_provider_label:
                try:
                    from urllib.parse import urlparse
                    _aux_provider_label = (
                        urlparse(aux_base_url).hostname or aux_base_url
                    )
                except Exception:
                    _aux_provider_label = aux_base_url or "auto"
            _main_label = (
                f"{_main_model} ({_main_provider})"
                if _main_provider
                else _main_model
            )
            _aux_label = f"{aux_model} ({_aux_provider_label})"
            msg = (
                f"⚠ Compression model {_aux_label} context is "
                f"{aux_context:,} tokens, but the main model "
                f"{_main_label}'s compression threshold was "
                f"{old_threshold:,} tokens. "
                f"Auto-lowered this session's threshold to "
                f"{new_threshold:,} tokens so compression can run.\n"
                f"  To make this permanent, edit config.yaml — either:\n"
                f"  1. Use a larger compression model:\n"
                f"       auxiliary:\n"
                f"         compression:\n"
                f"           model: <model-with-{old_threshold:,}+-context>\n"
                f"  2. Lower the compression threshold:\n"
                f"       compression:\n"
                f"         threshold: 0.{safe_pct:02d}"
            )
            agent._compression_warning = msg
            agent._emit_status(msg)
            logger.warning(
                "Auxiliary compression model %s has %d token context, "
                "below the main model's compression threshold of %d "
                "tokens — auto-lowered session threshold to %d to "
                "keep compression working.",
                aux_model,
                aux_context,
                old_threshold,
                new_threshold,
            )
    except ValueError:
        # Hard rejections (aux below minimum context) must propagate
        # so the session refuses to start.
        raise
    except Exception as exc:
        logger.debug(
            "Compression feasibility check failed (non-fatal): %s", exc
        )


def replay_compression_warning(agent: Any) -> None:
    """Re-send the compression warning through ``status_callback``.

    During ``__init__`` the gateway's ``status_callback`` is not yet
    wired, so ``_emit_status`` only reaches ``_vprint`` (CLI).  This
    method is called once at the start of the first
    ``run_conversation()`` — by then the gateway has set the callback,
    so every platform (Telegram, Discord, Slack, etc.) receives the
    warning.
    """
    msg = getattr(agent, "_compression_warning", None)
    if msg and agent.status_callback:
        try:
            agent.status_callback("lifecycle", msg)
        except Exception:
            pass


def _route_precompress_insight_to_lessons(insight: Any, session_id: str = "",
                                          task_type: str = "") -> bool:
    """Persist a pre-compression distilled insight into the lessons store so it
    isn't lost when compression discards the context (previously the
    ``on_pre_compress`` return value was dropped). Best-effort and cache-safe:
    a file write done AFTER the sanctioned compression mutation, never touching
    the live conversation / system prompt / toolset. Returns True if written.
    See plans/self-improvement-roadmap.md 2.3.
    """
    text = str(insight or "").strip()
    if not text:
        return False
    try:
        from agent.lessons import record_lesson, screen_lesson
        # Red-team screen before persisting (gap G3): a pre-compression insight is
        # distilled from context that may contain untrusted content, and once
        # stored it is pushed into future turns — so vet it through the same gate
        # sleep-time synthesis uses, rather than trusting it blindly.
        screened_text, screened = screen_lesson(text[:600])
        if screened_text is None:
            logger.debug("compression insight rejected by red-team gate")
            return False
        rec = record_lesson(screened_text, source="compression",
                            task_type=task_type,
                            session_id=session_id or "", screened=screened)
        return rec is not None
    except Exception as exc:
        logger.debug("compression learning sink failed: %s", exc)
        return False


def _carry_goal_to_new_session(session_db: Any, old_session_id: str, new_session_id: str) -> None:
    """Move the conversation's standing /goal, and a plan awaiting approval, to the continuation session."""
    from agent.plan_mode import move_criteria

    move_criteria(old_session_id, new_session_id)
    try:
        from janus_cli.goals import GOAL_META_PREFIX, HANDOFF_META_PREFIX

        session_db.rekey_meta((GOAL_META_PREFIX, HANDOFF_META_PREFIX), old_session_id, new_session_id)
    except Exception as exc:
        logger.warning("Could not carry the session goal across compression: %s", exc)


def _goal_model(agent: Any) -> None:
    """Give a goal that keeps failing the same way a stronger model (``goals.escalate``), and take it back after.

    Only at a compression: the prompt is rebuilt there anyway, so no prompt cache is lost.
    """
    if not getattr(agent, "_session_db", None):
        return
    try:
        from janus_cli import goals

        before = getattr(agent, "_goal_model_before", None)
        if not isinstance(before, dict) and goals._goals_config().get("escalate") is not True:
            return
        state = goals.load_goal(agent.session_id or "")
        active = state is not None and state.status == "active"
        if isinstance(before, dict):
            if agent.model != before["escalated_to"]:
                agent._goal_model_before = None  # the user has picked another since
            elif not active:
                agent.switch_model(before["model"], before["provider"], api_key=before["api_key"],
                                   base_url=before["base_url"], api_mode=before["api_mode"])
                agent._goal_model_before = None
            return
        if not active or state.gap_repeats < goals._SAME_GAPS:
            return
        from agent.model_routing import strongest
        from janus_cli.runtime_provider import resolve_runtime_provider

        wanted = strongest()
        provider = wanted["provider"] or agent.provider
        if not wanted["model"] or (wanted["model"], provider) == (agent.model, agent.provider):
            return
        runtime = resolve_runtime_provider(requested=provider, target_model=wanted["model"])
        if not runtime.get("api_key"):
            return
        before = {key: getattr(agent, key) for key in ("model", "provider", "api_key", "base_url", "api_mode")}
        agent.switch_model(wanted["model"], runtime.get("provider") or provider, api_key=runtime["api_key"],
                           base_url=runtime.get("base_url") or "", api_mode=runtime.get("api_mode") or "")
        agent._goal_model_before = {**before, "escalated_to": agent.model}
        agent._emit_status(f"⬆️ The goal keeps failing the same way; going on with {wanted['model']}")
    except Exception as exc:
        logger.warning("the goal's model was not changed: %s", exc)


def _goal_state_block(agent: Any) -> str:
    """The standing goal's state, for an agent that owns its session."""
    if not getattr(agent, "_session_db", None):
        return ""
    try:
        from janus_cli.goals import state_block

        return state_block(agent.session_id or "")
    except Exception as exc:
        logger.debug("goal state not put back after compression: %s", exc)
        return ""


def _acquire_lock(agent: Any, lock_db: Any, session_id: str) -> Tuple[bool, Optional[str]]:
    """Take the session's compression lock: (may compress, holder to release).

    Atomic, state.db-backed lock per session_id.  Without this, two
    AIAgent instances that share the same session_id (most commonly the
    parent-turn agent and its background-review fork — see
    ``agent/background_review.py``: ``review_agent.session_id =
    agent.session_id``) can each call compress() on overlapping
    snapshots of the same conversation.  Both succeed, both rotate
    ``agent.session_id`` to a fresh id, both create child sessions in
    state.db parented to the same old id.  The gateway's SessionEntry
    only catches one rotation, so the other child becomes an orphan
    that silently accumulates writes — Damien's repro shape.

    Acquire keyed on the OLD session_id (the rotation target's parent),
    because that's the id that competing paths see and read from
    SessionEntry at the start of their own compression attempt.

    If we can't acquire the lock, another path is mid-compression on
    this session.  Aborting is correct: the messages are unchanged, the
    other path's rotation will produce the canonical new session_id,
    and our caller's auto-compress loop sees ``len(returned) == len(input)``
    and stops retrying for this cycle. The session is NOT corrupted —
    we just sit out this round and let the winner finish.
    """
    if lock_db is None or not session_id:
        return True, None
    holder = _compression_lock_holder(agent)
    # Probe whether the lock subsystem is actually available on this
    # SessionDB instance.  A process running mismatched module versions
    # (e.g. ``conversation_compression.py`` reloaded after a pull but the
    # long-lived ``janus_state.SessionDB`` class still bound to the
    # pre-#34351 version in memory) has the call site but not the method.
    # In that case ``try_acquire_compression_lock`` raises AttributeError —
    # NOT a ``sqlite3.Error`` — so the method's own fail-open guard never
    # runs and the exception propagates to the outer agent loop, which
    # prints the error and retries.  Because compression never succeeds,
    # the token count never drops and the loop re-triggers compaction
    # forever (the "API call #47/#48/#49 ... has no attribute
    # try_acquire_compression_lock" spin).  Fail OPEN here: if the lock
    # subsystem is missing or broken in any unexpected way, skip locking
    # and proceed with compression.  Skipping the lock risks a rare
    # concurrent-compression session fork; an infinite no-progress loop
    # that never compresses at all is strictly worse.
    try:
        acquired = lock_db.try_acquire_compression_lock(session_id, holder)
    except Exception as _lock_err:
        # Broken/absent lock subsystem (version skew, etc.).  Log once
        # per session and proceed WITHOUT the lock rather than letting
        # the exception spin the outer loop.
        if getattr(agent, "_last_compression_lock_error_sid", None) != session_id:
            agent._last_compression_lock_error_sid = session_id
            logger.warning(
                "compression lock subsystem unavailable for session=%s "
                "(%s: %s) — proceeding without lock. This usually means a "
                "stale in-memory module after an update; restart the "
                "process (or `janus update`) to resync.",
                session_id, type(_lock_err).__name__, _lock_err,
            )
        return True, None  # we don't own anything to release
    if acquired:
        return True, holder

    try:
        existing = lock_db.get_compression_lock_holder(session_id)
    except Exception:
        existing = None
    logger.warning(
        "compression skipped: another path is compressing session=%s "
        "(holder=%s) — returning messages unchanged to avoid session fork",
        session_id, existing,
    )
    # Surface to the user once — quiet for downstream auto-compress loops
    if getattr(agent, "_last_compression_lock_warning_sid", None) != session_id:
        agent._last_compression_lock_warning_sid = session_id
        try:
            agent._emit_warning(
                "⚠ Skipping concurrent compression — another path "
                "is already compressing this session. Will retry "
                "after it finishes."
            )
        except Exception:
            pass
    return False, None


def _current_system_prompt(agent: Any, system_message: str) -> str:
    """The prompt in use, for a compression that changes nothing."""
    return getattr(agent, "_cached_system_prompt", None) or agent._build_system_prompt(system_message)


def _before_compression(agent: Any, messages: list) -> str:
    """Save what is about to be discarded; returns the memory provider's insight."""
    # Notify external memory provider before compression discards context, and
    # CAPTURE its distilled insight so we can persist it post-compression (the
    # return value was previously dropped). See plans/self-improvement-roadmap.md 2.3.
    insight = ""
    if agent._memory_manager:
        try:
            insight = agent._memory_manager.on_pre_compress(messages) or ""
        except Exception:
            insight = ""

    # Memory flush (memory.flush_before_compaction, default off): mine durable
    # facts from the not-yet-flushed conversation into MEMORY.md/USER.md before
    # the compressor discards it. Files only; never blocks compaction.
    try:
        from agent.memory_flush import flush_before_compaction
        flush_before_compaction(agent, messages)
    except Exception as _flush_err:
        logger.debug("memory flush before compaction failed: %s", _flush_err)
    return insight


def _keep_insight(agent: Any, messages: list, insight: str) -> None:
    """Route the captured pre-compression insight into the durable lessons store.

    Cache-safe: the history has changed already. The first user turn is a cheap
    task_type (same pattern as auto_mine's topic), so compression-sourced
    lessons carry retrieval signal instead of all landing in the "general"
    bucket.
    """
    first_user = next(
        (str(m.get("content", "")).strip()[:60]
         for m in messages
         if isinstance(m, dict) and m.get("role") == "user"
         and str(m.get("content", "")).strip()),
        "",
    )
    _route_precompress_insight_to_lessons(
        insight, session_id=getattr(agent, "session_id", "") or "",
        task_type=first_user)


def _warn_about_summary(agent: Any) -> None:
    """Tell the user, once per cause, that the summary did not go as configured."""
    summary_error = getattr(agent.context_compressor, "_last_summary_error", None)
    if summary_error:
        if getattr(agent, "_last_compression_summary_warning", None) != summary_error:
            agent._last_compression_summary_warning = summary_error
            agent._emit_warning(
                f"⚠ Compression summary failed: {summary_error}. "
                "Inserted a fallback context marker."
            )
        return
    # No hard failure — but did the configured aux model error out
    # and get recovered by retrying on main?  Surface that so users
    # know their auxiliary.compression.model setting is broken even
    # though compression succeeded.
    failed_model = getattr(agent.context_compressor, "_last_aux_model_failure_model", None)
    failure = getattr(agent.context_compressor, "_last_aux_model_failure_error", None)
    if failed_model:
        # Dedup on (model, error) so we don't spam on every compaction
        key = (failed_model, failure)
        if getattr(agent, "_last_aux_fallback_warning_key", None) != key:
            agent._last_aux_fallback_warning_key = key
            agent._emit_warning(
                f"ℹ Configured compression model '{failed_model}' failed "
                f"({failure or 'unknown error'}). Recovered using main model — "
                "check auxiliary.compression.model in config.yaml."
            )


def _split_session(agent: Any, messages: list, new_system_prompt: str) -> str:
    """Continue in a new session row; returns the old session's id.

    The id is "" when the session was not split. It is returned also when a
    later step failed, because ``agent.session_id`` has changed by then.
    """
    if not agent._session_db:
        return ""
    old_session_id = ""
    try:
        # Propagate title to the new session with auto-numbering
        old_title = agent._session_db.get_session_title(agent.session_id)
        # Trigger memory extraction on the old session before it rotates.
        agent.commit_memory_session(messages)
        agent._session_db.end_session(agent.session_id, "compression")
        old_session_id = agent.session_id
        agent.session_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        try:
            from gateway.session_context import set_current_session_id

            set_current_session_id(agent.session_id)
        except Exception:
            os.environ["JANUS_SESSION_ID"] = agent.session_id
        # The CLI, gateway and TUI look up a standing /goal under
        # agent.session_id from here on, so it moves now, before a
        # failed create_session below could strand it. Agents that
        # borrow another agent's session id (the background-review
        # fork) are built without a session_db and never get here.
        _carry_goal_to_new_session(agent._session_db, old_session_id, agent.session_id)
        agent._session_db_created = False
        agent._session_db.create_session(
            session_id=agent.session_id,
            source=agent.platform or os.environ.get("JANUS_SESSION_SOURCE", "cli"),
            model=agent.model,
            model_config=agent._session_init_model_config,
            parent_session_id=old_session_id,
        )
        agent._session_db_created = True
        # Auto-number the title for the continuation session
        if old_title:
            try:
                new_title = agent._session_db.get_next_title_in_lineage(old_title)
                agent._session_db.set_session_title(agent.session_id, new_title)
            except Exception as e:
                logger.debug("Could not propagate title on compression: %s", e)
        agent._session_db.update_system_prompt(agent.session_id, new_system_prompt)
        # Reset flush cursor — new session starts with no messages written
        agent._last_flushed_db_idx = 0
    except Exception as e:
        logger.warning("Session DB compression split failed — new session will NOT be indexed: %s", e)
    return old_session_id or ""


def _announce_compression(agent: Any, compressed: list, old_session_id: str, messages_before: int) -> None:
    """Tell the context engine, memory providers and plugins.

    They are observers: a failure in one never affects the compaction.
    """
    # Notify the context engine that the session_id rotated because of
    # compression (not a fresh /new). Plugin engines (e.g. janus-lcm) use
    # boundary_reason="compression" to preserve DAG lineage across the
    # rollover instead of re-initializing fresh per-session state.
    # See janus-lcm#68. Built-in ContextCompressor ignores kwargs.
    try:
        if old_session_id and hasattr(agent.context_compressor, "on_session_start"):
            agent.context_compressor.on_session_start(
                agent.session_id or "",
                boundary_reason="compression",
                old_session_id=old_session_id,
                conversation_id=getattr(agent, "_gateway_session_key", None),
            )
    except Exception as _ce_err:
        logger.debug("context engine on_session_start (compression): %s", _ce_err)

    # Notify memory providers of the compression-driven session_id rotation
    # so provider-cached per-session state (Hindsight's _document_id,
    # accumulated turn buffers, counters) refreshes. reset=False because
    # the logical conversation continues; only the id and DB row rolled
    # over. See #6672.
    try:
        if old_session_id and agent._memory_manager:
            agent._memory_manager.on_session_switch(
                agent.session_id or "",
                parent_session_id=old_session_id,
                reset=False,
                reason="compression",
            )
    except Exception as _me_err:
        logger.debug("memory manager on_session_switch (compression): %s", _me_err)

    # Post-compaction lifecycle: memory providers and plugins see the
    # compacted transcript (return values are ignored).
    try:
        if agent._memory_manager:
            agent._memory_manager.on_post_compress(
                compressed,
                old_session_id=old_session_id,
                new_session_id=agent.session_id or "",
            )
    except Exception as _pc_err:
        logger.debug("memory manager on_post_compress: %s", _pc_err)
    try:
        from janus_cli.plugins import invoke_hook as _invoke_hook
        _invoke_hook(
            "post_compress",
            session_id=agent.session_id or "",
            old_session_id=old_session_id,
            messages_before=messages_before,
            messages_after=len(compressed),
            compression_count=getattr(agent.context_compressor, "compression_count", 0),
            messages=compressed,
        )
    except Exception as _ph_err:
        logger.debug("post_compress plugin hook: %s", _ph_err)


def _compress_locked(
    agent: Any,
    messages: list,
    system_message: str,
    *,
    approx_tokens: Optional[int],
    task_id: str,
    focus_topic: Optional[str],
    force: bool,
) -> Tuple[list, str]:
    """:func:`compress_context`, for the one path that may compress now."""
    messages_before = len(messages)
    insight = _before_compression(agent, messages)
    try:
        compressed = agent.context_compressor.compress(messages, current_tokens=approx_tokens, focus_topic=focus_topic, force=force)
    except TypeError:
        # Plugin context engine with strict signature that doesn't accept
        # focus_topic / force — fall back to calling without them.
        compressed = agent.context_compressor.compress(messages, current_tokens=approx_tokens)

    # Portal mode: a run that ends during the summary has no summary. Its
    # conversation must stay whole for the next turn.
    gate = getattr(agent, "tool_gate", None)
    if gate is not None and gate.ending():
        return messages, _current_system_prompt(agent, system_message)

    # If compression aborted (aux LLM failed to produce a usable summary)
    # the compressor returns the input messages unchanged.  Surface the
    # error to the user, skip the session-rotation work entirely (no
    # session has logically ended), and let auto-compress callers detect
    # the no-op via len(returned) == len(input).
    if getattr(agent.context_compressor, "_last_compress_aborted", False):
        _err = getattr(agent.context_compressor, "_last_summary_error", None) or "unknown error"
        if getattr(agent, "_last_compression_summary_warning", None) != _err:
            agent._last_compression_summary_warning = _err
            agent._emit_warning(
                f"⚠ Compression aborted: {_err}. "
                "No messages were dropped — conversation continues unchanged. "
                "Run /compress to retry, or /new to start a fresh session."
            )
        return messages, _current_system_prompt(agent, system_message)

    # Compression committed (not aborted).
    _keep_insight(agent, messages, insight)
    _warn_about_summary(agent)

    todo_snapshot = agent._todo_store.format_for_injection()
    goal_state = _goal_state_block(agent)
    if goal_state:
        todo_snapshot = f"{goal_state}\n\n{todo_snapshot}" if todo_snapshot else goal_state
    if todo_snapshot:
        compressed.append({"role": "user", "content": todo_snapshot})

    _goal_model(agent)
    agent._invalidate_system_prompt()
    new_system_prompt = agent._build_system_prompt(system_message)
    agent._cached_system_prompt = new_system_prompt

    old_session_id = _split_session(agent, messages, new_system_prompt)
    _announce_compression(agent, compressed, old_session_id, messages_before)

    # Warn on repeated compressions (quality degrades with each pass)
    _cc = agent.context_compressor.compression_count
    if _cc >= 2:
        agent._vprint(
            f"{agent.log_prefix}⚠️  Session compressed {_cc} times — "
            f"accuracy may degrade. Consider /new to start fresh.",
            force=True,
        )

    # Keep the post-compression rough estimate for diagnostics, but do not
    # treat it as provider-reported prompt usage. Schema-heavy rough estimates
    # can remain above threshold even after the next real API request fits.
    _compressed_est = estimate_request_tokens_rough(
        compressed,
        system_prompt=new_system_prompt or "",
        tools=agent.tools or None,
    )
    agent.context_compressor.last_compression_rough_tokens = _compressed_est
    agent.context_compressor.last_prompt_tokens = -1
    agent.context_compressor.last_completion_tokens = 0
    agent.context_compressor.awaiting_real_usage_after_compression = True

    # Clear the file-read dedup cache.  After compression the original
    # read content is summarised away — if the model re-reads the same
    # file it needs the full content, not a "file unchanged" stub.
    try:
        from tools.file_tools import reset_file_dedup
        reset_file_dedup(task_id)
    except Exception:
        pass

    logger.info(
        "context compression done: session=%s messages=%d->%d rough_tokens=~%s awaiting_real_usage=true",
        agent.session_id or "none", messages_before, len(compressed),
        f"{_compressed_est:,}",
    )
    return compressed, new_system_prompt


def compress_context(
    agent: Any,
    messages: list,
    system_message: str,
    *,
    approx_tokens: Optional[int] = None,
    task_id: str = "default",
    focus_topic: Optional[str] = None,
    force: bool = False,
) -> Tuple[list, str]:
    """Compress conversation context and split the session in SQLite.

    Args:
        agent: The owning :class:`AIAgent`.
        messages: Current message history (will be summarised).
        system_message: Current system prompt; rebuilt after compression.
        approx_tokens: Pre-compression token estimate, logged for ops.
        task_id: Tool task scope (used for clearing file-read dedup state).
        focus_topic: Optional focus string for guided compression — the
            summariser will prioritise preserving information related to
            this topic.  Inspired by Claude Code's ``/compact <focus>``.
        force: If True, bypass any active summary-failure cooldown.  Set
            by the manual ``/compress`` slash command so users can retry
            immediately after an auto-compress abort.  Auto-compress
            callers use the default ``False``.

    Returns:
        ``(compressed_messages, new_system_prompt)`` tuple.  When
        compression aborts (aux LLM failed to produce a usable summary),
        returns the original messages unchanged and the existing system
        prompt — the session is NOT rotated.  Callers should detect the
        no-op via ``len(returned) == len(input)`` and stop the retry loop.
    """
    # Lazy feasibility check — run the auxiliary-provider probe + context
    # length lookup just-in-time on the first compression attempt instead of
    # at AIAgent.__init__. Saves ~400ms cold off every short session that
    # never reaches the threshold (the vast majority of ``chat -q`` runs).
    # The check itself sets ``agent._compression_warning`` so the
    # status-callback replay machinery still emits the warning to the user
    # the first time it would matter.
    if not getattr(agent, "_compression_feasibility_checked", False):
        # Mark as checked only after the probe completes. If the check
        # raises (e.g. a fatal aux-context ValueError that aborts the
        # session), leaving the flag unset is harmless; a non-fatal
        # transient failure is swallowed inside the function so the flag
        # is set normally on the next successful pass.
        check_compression_model_feasibility(agent)
        agent._compression_feasibility_checked = True

    logger.info(
        "context compression started: session=%s messages=%d tokens=~%s model=%s focus=%r",
        agent.session_id or "none", len(messages),
        f"{approx_tokens:,}" if approx_tokens else "unknown", agent.model,
        focus_topic,
    )
    agent._emit_status(
        "🗜️ Compacting context — summarizing earlier conversation so I can continue..."
    )

    lock_db = getattr(agent, "_session_db", None)
    lock_sid = agent.session_id or ""
    may_compress, lock_holder = _acquire_lock(agent, lock_db, lock_sid)
    if not may_compress:
        return messages, _current_system_prompt(agent, system_message)
    try:
        return _compress_locked(
            agent, messages, system_message,
            approx_tokens=approx_tokens, task_id=task_id, focus_topic=focus_topic, force=force,
        )
    finally:
        # Release the lock on the OLD session_id, and only now: after the
        # rotation and all post-rotation bookkeeping (memory manager, context
        # engine, file dedup) ran. A concurrent path that wakes up the moment
        # we release will see the NEW session_id in state.db / SessionEntry
        # and acquire on that — no race against our just-finished work. After
        # ANY failure the lock must go too, or the session stays blocked from
        # compression until the lock expires.
        if lock_db is not None and lock_holder:
            try:
                lock_db.release_compression_lock(lock_sid, lock_holder)
            except Exception as _rel_err:
                logger.debug("compression lock release failed: %s", _rel_err)


def try_shrink_image_parts_in_messages(api_messages: list) -> bool:
    """Re-encode all native image parts at a smaller size to recover from
    image-too-large errors (Anthropic 5 MB, unknown other providers).

    Mutates ``api_messages`` in place. Returns True if any image part was
    actually replaced, False if there were no image parts to shrink or
    Pillow couldn't help (caller should surface the original error).

    Strategy: look for ``image_url`` / ``input_image`` parts carrying a
    ``data:image/...;base64,...`` payload.  For each one whose encoded
    size exceeds 4 MB (a safe target that slides under Anthropic's 5 MB
    ceiling with header overhead), write the base64 to a tempfile, call
    ``vision_tools._resize_image_for_vision`` to produce a smaller data
    URL, and substitute it in place.

    Non-data-URL images (http/https URLs) are not touched — the provider
    fetches those itself and the size limit is different.
    """
    if not api_messages:
        return False

    try:
        from tools.vision_tools import _resize_image_for_vision
    except Exception as exc:
        logger.warning("image-shrink recovery: vision_tools unavailable — %s", exc)
        return False

    # 4 MB target leaves comfortable headroom under Anthropic's 5 MB.
    # Non-Anthropic providers we haven't observed rejecting are fine with
    # much larger; shrinking to 4 MB here loses quality but only fires
    # after a confirmed provider rejection, so the alternative is failure.
    target_bytes = 4 * 1024 * 1024
    # Anthropic enforces an 8000px per-side dimension cap independently of
    # the 5 MB byte cap.  A tall screenshot can be well under 5 MB yet far
    # over 8000px (e.g. 1200×12000 at 0.06 MB).  We check pixel dimensions
    # even when the byte budget is fine.
    max_dimension = 8000
    changed_count = 0
    # Track parts that are over the target but could NOT be shrunk under it.
    # If any survive, retrying is pointless — the same oversized payload will
    # be re-sent and rejected again, wasting the single retry budget.  We only
    # report success (caller retries) when every over-threshold image was
    # actually brought under the target.
    unshrinkable_oversized = 0

    def _shrink_data_url(url: str) -> Optional[str]:
        """Return a smaller data URL, or None if shrink can't help."""
        if not isinstance(url, str) or not url.startswith("data:"):
            return None

        # Check both byte size AND pixel dimensions.
        needs_shrink = len(url) > target_bytes  # over byte budget
        if not needs_shrink:
            # Even if bytes are fine, check pixel dimensions against
            # Anthropic's 8000px cap.  A tall image can be tiny in bytes
            # yet huge in pixels.
            try:
                import base64 as _b64_dim
                header_d, _, data_d = url.partition(",")
                if not data_d:
                    return None
                raw_d = _b64_dim.b64decode(data_d)
                from PIL import Image as _PILImage
                import io as _io_dim
                with _PILImage.open(_io_dim.BytesIO(raw_d)) as _img:
                    if max(_img.size) <= max_dimension:
                        return None  # both bytes and pixels are fine
                needs_shrink = True  # pixels exceed limit, force shrink
            except Exception:
                # If we can't check dimensions (Pillow unavailable, corrupt
                # image, etc.), fall back to byte-only check.
                return None

        try:
            header, _, data = url.partition(",")
            mime = "image/jpeg"
            if header.startswith("data:"):
                mime_part = header[len("data:"):].split(";", 1)[0].strip()
                if mime_part.startswith("image/"):
                    mime = mime_part
            import base64 as _b64
            raw = _b64.b64decode(data)
            suffix = {
                "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp",
                "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/bmp": ".bmp",
            }.get(mime, ".jpg")
            tmp = tempfile.NamedTemporaryFile(
                prefix="janus_shrink_", suffix=suffix, delete=False,
            )
            try:
                tmp.write(raw)
                tmp.close()
                resized = _resize_image_for_vision(
                    Path(tmp.name),
                    mime_type=mime,
                    max_base64_bytes=target_bytes,
                    max_dimension=max_dimension,
                )
            finally:
                try:
                    Path(tmp.name).unlink(missing_ok=True)
                except Exception:
                    pass
            if not resized or len(resized) >= len(url):
                # Shrink didn't help (or made it bigger — corrupt input?).
                return None
            return resized
        except Exception as exc:
            logger.warning("image-shrink recovery: re-encode failed — %s", exc)
            return None

    for msg in api_messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype not in {"image_url", "input_image"}:
                continue
            image_value = part.get("image_url")
            # OpenAI chat.completions: {"image_url": {"url": "data:..."}}
            # OpenAI Responses: {"image_url": "data:..."}
            if isinstance(image_value, dict):
                url = image_value.get("url", "")
                resized = _shrink_data_url(url)
                if resized:
                    image_value["url"] = resized
                    changed_count += 1
                elif isinstance(url, str) and url.startswith("data:") \
                        and len(url) > target_bytes:
                    unshrinkable_oversized += 1
            elif isinstance(image_value, str):
                resized = _shrink_data_url(image_value)
                if resized:
                    part["image_url"] = resized
                    changed_count += 1
                elif image_value.startswith("data:") \
                        and len(image_value) > target_bytes:
                    unshrinkable_oversized += 1

    if changed_count:
        logger.info(
            "image-shrink recovery: re-encoded %d image part(s) to fit under %.0f MB",
            changed_count, target_bytes / (1024 * 1024),
        )
    if unshrinkable_oversized:
        # At least one oversized image could not be shrunk under the target.
        # Retrying would re-send it and fail identically, so signal "no
        # progress" even if other parts shrank — the caller will surface the
        # original error rather than burning its single retry on a no-op.
        logger.warning(
            "image-shrink recovery: %d oversized image part(s) could not be "
            "shrunk under %.0f MB — not retrying (would re-send rejected payload)",
            unshrinkable_oversized, target_bytes / (1024 * 1024),
        )
        return False
    return changed_count > 0


__all__ = [
    "check_compression_model_feasibility",
    "replay_compression_warning",
    "compress_context",
    "try_shrink_image_parts_in_messages",
]
