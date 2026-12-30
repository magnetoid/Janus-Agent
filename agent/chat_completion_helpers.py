"""Helper functions for the chat-completions code path.

Extracted from :class:`AIAgent` for cleanliness — bodies of the
non-streaming API call, request kwargs builder, assistant-message
materializer, provider-fallback activator, max-iterations handler,
and per-turn resource cleanup.

Each function takes the parent ``AIAgent`` as its first argument
(``agent``).  :class:`AIAgent` keeps thin forwarder methods so call
sites unchanged.  Symbols that tests patch on ``run_agent`` (e.g.
``cleanup_vm`` / ``cleanup_browser`` in
``test_zombie_process_cleanup.py``) are resolved through
:func:`_ra` so the patch contract is preserved.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Dict, Optional

from janus_cli.timeouts import get_provider_request_timeout, get_provider_stale_timeout
from janus_constants import PARTIAL_STREAM_STUB_ID, FINISH_REASON_LENGTH
from agent.error_classifier import FailoverReason
from agent.model_metadata import is_local_endpoint
from agent.reasoning_raise import current_reasoning
from agent.message_sanitization import (
    _sanitize_surrogates,
    _repair_tool_call_arguments,
)
from tools.terminal_tool import is_persistent_env
from utils import base_url_host_matches, base_url_hostname, env_int

logger = logging.getLogger(__name__)


def _ra():
    """Lazy ``run_agent`` reference.

    Used to honor test patches like
    ``patch("run_agent.cleanup_vm")`` / ``patch("run_agent.cleanup_browser")``
    that target symbols imported into ``run_agent``'s namespace.
    """
    import run_agent
    return run_agent


def estimate_request_context_tokens(api_payload: Any) -> int:
    """Estimate context/load tokens from an API payload, dict or messages list.

    The stale-call detectors historically assumed a Chat Completions request:
    they pulled ``api_kwargs["messages"]`` and ran a cheap char/4 estimate.
    Codex / Responses API requests carry the conversational payload in
    ``input`` (with additional load in ``instructions`` and ``tools``), so the
    legacy estimator reported ~0 tokens for every Codex turn and the
    context-tier scaling never fired.

    This helper handles both shapes:
      - bare list -> treat as Chat Completions ``messages``
      - dict with ``messages`` -> Chat Completions (+ ``tools`` if present)
      - dict with ``input`` -> Responses API (+ ``instructions``/``tools``)
      - any other dict -> fall back to summing string values
    """

    def _chars(value: Any) -> int:
        if value is None:
            return 0
        if isinstance(value, str):
            return len(value)
        return len(str(value))

    def _message_chars(messages: Any) -> int:
        if not isinstance(messages, list):
            return _chars(messages)
        return sum(_chars(item) for item in messages)

    if isinstance(api_payload, list):
        return _message_chars(api_payload) // 4

    if isinstance(api_payload, dict):
        messages = api_payload.get("messages")
        if isinstance(messages, list):
            total_chars = _message_chars(messages)
            if "tools" in api_payload:
                total_chars += _chars(api_payload.get("tools"))
            return total_chars // 4

        if "input" in api_payload:
            total_chars = (
                _chars(api_payload.get("input"))
                + _chars(api_payload.get("instructions"))
                + _chars(api_payload.get("tools"))
            )
            return total_chars // 4

        return sum(_chars(value) for value in api_payload.values()) // 4

    return _chars(api_payload) // 4


def _is_openai_codex_backend(agent) -> bool:
    base_url_lower = str(getattr(agent, "_base_url_lower", "") or "")
    base_url_hostname = str(getattr(agent, "_base_url_hostname", "") or "")
    return (
        getattr(agent, "provider", None) == "openai-codex"
        or (
            base_url_hostname == "chatgpt.com"
            and "/backend-api/codex" in base_url_lower
        )
    )


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


class _RequestClient:
    """The HTTP client of one request, closed at most once and by the right thread."""

    def __init__(self, agent):
        self._agent = agent
        self._lock = threading.Lock()
        self._client: Any = None
        self._owner_tid: Optional[int] = None

    def set(self, client: Any) -> Any:
        with self._lock:
            self._client = client
            # #29507: stamp the owning thread so a stranger-thread interrupt
            # only shuts the connection down rather than racing the worker
            # for FD ownership during ``client.close()``.
            self._owner_tid = threading.get_ident()
        return client

    def close(self, reason: str) -> None:
        # #29507: dispatch on the calling thread.
        #
        # When the worker reaches its ``finally`` it owns the close and we
        # pop + fully close. When a *stranger* thread (the interrupt-check
        # loop, a stale detector) drives the close, only shut the sockets
        # down so the worker's blocked ``recv``/``send`` unwinds with an
        # ``EPIPE`` / EOF — and let the worker close ``client`` from its own
        # thread on its way out. That avoids the FD-recycling race where the
        # kernel reassigned a just-closed TLS socket FD to ``kanban.db``, and
        # the still-live SSL BIO on the worker thread then wrote a 24-byte
        # TLS application-data record into the SQLite header (#29507).
        with self._lock:
            client = self._client
            stranger_thread = (
                client is not None
                and self._owner_tid is not None
                and self._owner_tid != threading.get_ident()
            )
            if not stranger_thread:
                # Owning thread (or no recorded owner) → pop and fully close.
                self._client = None
                self._owner_tid = None
        if client is None:
            return
        if stranger_thread:
            self._agent._abort_request_openai_client(client, reason=reason)
        else:
            self._agent._close_request_openai_client(client, reason=reason)


def interruptible_api_call(agent, api_kwargs: dict):
    """
    Run the API call in a background thread so the main conversation loop
    can detect interrupts without waiting for the full HTTP round-trip.

    Each worker thread gets its own OpenAI client instance. Interrupts only
    close that worker-local client, so retries and other requests never
    inherit a closed transport.

    Includes a stale-call detector: if no response arrives within the
    configured timeout, the connection is killed and an error raised so
    the main retry loop can try again with backoff / credential rotation /
    provider fallback.
    """
    result = {"response": None, "error": None}
    request = _RequestClient(agent)

    def _call():
        try:
            if agent.api_mode == "codex_responses":
                request_client = request.set(
                    agent._create_request_openai_client(
                        reason="codex_stream_request",
                        api_kwargs=api_kwargs,
                    )
                )
                result["response"] = agent._run_codex_stream(
                    api_kwargs,
                    client=request_client,
                    on_first_delta=getattr(agent, "_codex_on_first_delta", None),
                )
            elif agent.api_mode == "anthropic_messages":
                result["response"] = agent._anthropic_messages_create(api_kwargs)
            elif agent.api_mode == "bedrock_converse":
                # Bedrock uses boto3 directly — no OpenAI client needed.
                # normalize_converse_response produces an OpenAI-compatible
                # SimpleNamespace so the rest of the agent loop can treat
                # bedrock responses like chat_completions responses.
                from agent.bedrock_adapter import (
                    _get_bedrock_runtime_client,
                    invalidate_runtime_client,
                    is_stale_connection_error,
                    normalize_converse_response,
                )
                region = api_kwargs.pop("__bedrock_region__", "us-east-1")
                api_kwargs.pop("__bedrock_converse__", None)
                client = _get_bedrock_runtime_client(region)
                try:
                    raw_response = client.converse(**api_kwargs)
                except Exception as _bedrock_exc:
                    # Evict the cached client on stale-connection failures
                    # so the outer retry loop builds a fresh client/pool.
                    if is_stale_connection_error(_bedrock_exc):
                        invalidate_runtime_client(region)
                    raise
                result["response"] = normalize_converse_response(raw_response)
            else:
                request_client = request.set(
                    agent._create_request_openai_client(
                        reason="chat_completion_request",
                        api_kwargs=api_kwargs,
                    )
                )
                result["response"] = request_client.chat.completions.create(**api_kwargs)
        except Exception as e:
            result["error"] = e
        finally:
            request.close("request_complete")

    # ── Stale-call timeout (mirrors streaming stale detector) ────────
    # Non-streaming calls return nothing until the full response is
    # ready.  Without this, a hung provider can block for the full
    # httpx timeout (default 1800s) with zero feedback.  The stale
    # detector kills the connection early so the main retry loop can
    # apply richer recovery (credential rotation, provider fallback).
    _stale_timeout = agent._compute_non_stream_stale_timeout(api_kwargs)

    # ── Codex Responses stream watchdogs ────────────────────────────────
    # The chatgpt.com/backend-api/codex endpoint has an intermittent failure
    # mode where it accepts the connection but never emits a single stream
    # event (observed directly: 0 events, no HTTP status, the socket just
    # hangs). A fresh reconnect succeeds in ~2s, but the wall-clock stale
    # timeout (often 180–900s) makes us wait minutes before retrying. While no
    # stream event has arrived yet we apply a much shorter TTFB cutoff so the
    # main retry loop can reconnect promptly. Large subscription-backed Codex
    # requests can legitimately spend tens of seconds in backend admission /
    # prompt prefill before the first SSE event, so the no-byte TTFB watchdog
    # is disabled for large chatgpt.com/backend-api/codex requests. A second
    # failure mode emits an opening SSE frame and then stalls forever in SSL
    # read; for that we watch the gap since the last Codex stream event. This
    # matches Codex CLI's stream_idle_timeout model: any valid SSE event is
    # activity. Operators can tune via JANUS_CODEX_TTFB_TIMEOUT_SECONDS and
    # JANUS_CODEX_EVENT_STALE_TIMEOUT_SECONDS (0 disables each).
    _codex_watchdog_enabled = agent.api_mode == "codex_responses"
    _openai_codex_backend = _is_openai_codex_backend(agent)
    _est_tokens_for_codex_watchdog = estimate_request_context_tokens(api_kwargs)
    if _codex_watchdog_enabled and _openai_codex_backend:
        if _est_tokens_for_codex_watchdog > 100_000:
            _stale_timeout = max(_stale_timeout, 1200.0)
        elif _est_tokens_for_codex_watchdog > 50_000:
            _stale_timeout = max(_stale_timeout, 900.0)
        elif _est_tokens_for_codex_watchdog > 25_000:
            _stale_timeout = max(_stale_timeout, 600.0)

    if _est_tokens_for_codex_watchdog > 100_000:
        _codex_idle_timeout_default = 180.0
    elif _est_tokens_for_codex_watchdog > 50_000:
        _codex_idle_timeout_default = 120.0
    elif _est_tokens_for_codex_watchdog > 10_000:
        _codex_idle_timeout_default = 60.0
    else:
        _codex_idle_timeout_default = 12.0

    # No-byte TTFB cutoff. The OpenAI SDK's own streaming read timeout is far
    # longer (openai 2.x DEFAULT_TIMEOUT.read = 600s), so a tight 12s default
    # killed subscription-backed Codex requests mid-prefill before the backend
    # had a chance to emit its first SSE event. Default to 120s — long enough to
    # clear normal backend admission / prompt prefill, short enough to still
    # reconnect promptly when the socket is genuinely wedged. Set
    # JANUS_CODEX_TTFB_TIMEOUT_SECONDS=0 to disable this watchdog entirely.
    _ttfb_enabled = _codex_watchdog_enabled
    _ttfb_timeout = _env_float("JANUS_CODEX_TTFB_TIMEOUT_SECONDS", 120.0)
    if _ttfb_timeout <= 0:
        _ttfb_enabled = False
    elif _openai_codex_backend:
        _ttfb_disable_above = _env_float("JANUS_CODEX_TTFB_DISABLE_ABOVE_TOKENS", 25_000.0)
        _ttfb_strict = os.environ.get("JANUS_CODEX_TTFB_STRICT", "").strip().lower() in {
            "1", "true", "yes", "on"
        }
        if (
            not _ttfb_strict
            and _ttfb_disable_above > 0
            and _est_tokens_for_codex_watchdog >= _ttfb_disable_above
        ):
            _ttfb_enabled = False
            logger.info(
                "Disabling openai-codex no-byte TTFB watchdog for large request "
                "(context=~%s tokens >= %.0f). Waiting for backend response instead. "
                "Set JANUS_CODEX_TTFB_STRICT=1 to force early reconnects.",
                f"{_est_tokens_for_codex_watchdog:,}",
                _ttfb_disable_above,
            )
        else:
            _ttfb_cap = _env_float("JANUS_CODEX_TTFB_MAX_SECONDS", 120.0)
            if _ttfb_cap > 0 and _ttfb_timeout > _ttfb_cap:
                logger.info(
                    "Capping openai-codex no-byte TTFB timeout from %.0fs to %.0fs "
                    "(context=~%s tokens). Set JANUS_CODEX_TTFB_MAX_SECONDS to tune.",
                    _ttfb_timeout,
                    _ttfb_cap,
                    f"{_est_tokens_for_codex_watchdog:,}",
                )
                _ttfb_timeout = _ttfb_cap

    _codex_idle_enabled = _codex_watchdog_enabled
    _codex_idle_timeout = _env_float(
        "JANUS_CODEX_EVENT_STALE_TIMEOUT_SECONDS",
        _codex_idle_timeout_default,
    )
    if _codex_idle_timeout <= 0:
        _codex_idle_enabled = False

    if _codex_watchdog_enabled:
        # Reset before the worker starts so a marker left over from a previous
        # call on this agent can't be misread as first-byte for this one.
        agent._codex_stream_last_event_ts = None
        agent._codex_stream_last_progress_ts = None

    _call_start = time.time()
    agent._touch_activity("waiting for non-streaming API response")

    t = threading.Thread(target=_call, daemon=True)
    t.start()
    _poll_count = 0
    while t.is_alive():
        t.join(timeout=0.3)
        _poll_count += 1

        # Touch activity every ~30s so the gateway's inactivity
        # monitor knows we're alive while waiting for the response.
        if _poll_count % 100 == 0:  # 100 × 0.3s = 30s
            _elapsed = time.time() - _call_start
            agent._touch_activity(
                f"waiting for non-streaming response ({int(_elapsed)}s elapsed)"
            )

        _elapsed = time.time() - _call_start

        # TTFB detector: the Codex stream has produced no event at all and
        # we're past the first-byte cutoff → the backend opened the
        # connection but isn't responding. Kill it so the retry loop can
        # reconnect (a fresh connection typically succeeds in seconds),
        # instead of waiting out the much longer wall-clock stale timeout.
        if (
            _ttfb_enabled
            and _elapsed > _ttfb_timeout
            and getattr(agent, "_codex_stream_last_event_ts", None) is None
        ):
            _silent_hint: Optional[str] = None
            _hint_fn = getattr(agent, "_codex_silent_hang_hint", None)
            if callable(_hint_fn):
                try:
                    _silent_hint = _hint_fn(model=api_kwargs.get("model"))
                except Exception:
                    _silent_hint = None
            logger.warning(
                "Codex stream produced no bytes within TTFB cutoff "
                "(%.0fs > %.0fs, model=%s). Backend accepted the connection "
                "but sent no stream events. Killing connection so the retry "
                "loop can reconnect.",
                _elapsed, _ttfb_timeout, api_kwargs.get("model", "unknown"),
            )
            if _silent_hint:
                agent._buffer_status(
                    f"⚠️ No first byte from provider in {int(_elapsed)}s "
                    f"(codex stream, model: {api_kwargs.get('model', 'unknown')}). "
                    f"Reconnecting. {_silent_hint}"
                )
            else:
                agent._buffer_status(
                    f"⚠️ No first byte from provider in {int(_elapsed)}s "
                    f"(codex stream, model: {api_kwargs.get('model', 'unknown')}). "
                    f"Reconnecting."
                )
            try:
                request.close("codex_ttfb_kill")
            except Exception:
                pass
            agent._touch_activity(
                f"codex stream killed after {int(_elapsed)}s with no first byte"
            )
            # Wait briefly for the worker to notice the closed connection.
            t.join(timeout=2.0)
            if result["error"] is None and result["response"] is None:
                if _silent_hint:
                    result["error"] = TimeoutError(
                        f"Codex stream produced no bytes within {int(_elapsed)}s "
                        f"(TTFB threshold: {int(_ttfb_timeout)}s). {_silent_hint}"
                    )
                else:
                    result["error"] = TimeoutError(
                        f"Codex stream produced no bytes within {int(_elapsed)}s "
                        f"(TTFB threshold: {int(_ttfb_timeout)}s)"
                    )
            break

        # Stream-idle detector: the Codex backend emitted at least one SSE
        # frame, then stopped emitting events. Valid keepalive / in_progress
        # frames refresh _codex_stream_last_event_ts and should not be killed.
        _last_codex_event_ts = getattr(agent, "_codex_stream_last_event_ts", None)
        if (
            _codex_idle_enabled
            and _last_codex_event_ts is not None
            and (time.time() - _last_codex_event_ts) > _codex_idle_timeout
        ):
            _event_stale_elapsed = time.time() - _last_codex_event_ts
            logger.warning(
                "Codex stream produced no SSE events for %.0fs after first byte "
                "(threshold %.0fs, model=%s, context=~%s tokens). Killing "
                "connection so the retry loop can reconnect.",
                _event_stale_elapsed,
                _codex_idle_timeout,
                api_kwargs.get("model", "unknown"),
                f"{_est_tokens_for_codex_watchdog:,}",
            )
            agent._buffer_status(
                f"⚠️ Codex stream sent no events for {int(_event_stale_elapsed)}s "
                f"after first byte (model: {api_kwargs.get('model', 'unknown')}). "
                f"Reconnecting."
            )
            try:
                request.close("codex_stream_idle_kill")
            except Exception:
                pass
            agent._touch_activity(
                f"codex stream killed after {int(_event_stale_elapsed)}s with no SSE events"
            )
            t.join(timeout=2.0)
            if result["error"] is None and result["response"] is None:
                result["error"] = TimeoutError(
                    f"Codex stream produced no SSE events for {int(_event_stale_elapsed)}s "
                    f"after first byte (threshold: {int(_codex_idle_timeout)}s)"
                )
            break

        # Stale-call detector: kill the connection if no response
        # arrives within the configured timeout.
        if _elapsed > _stale_timeout:
            _est_ctx = estimate_request_context_tokens(api_kwargs)
            _silent_hint: Optional[str] = None
            _hint_fn = getattr(agent, "_codex_silent_hang_hint", None)
            if callable(_hint_fn):
                try:
                    _silent_hint = _hint_fn(model=api_kwargs.get("model"))
                except Exception:
                    _silent_hint = None
            logger.warning(
                "Non-streaming API call stale for %.0fs (threshold %.0fs). "
                "model=%s context=~%s tokens. Killing connection.",
                _elapsed, _stale_timeout,
                api_kwargs.get("model", "unknown"), f"{_est_ctx:,}",
            )
            if _silent_hint:
                agent._buffer_status(
                    f"⚠️ No response from provider for {int(_elapsed)}s "
                    f"(non-streaming, model: {api_kwargs.get('model', 'unknown')}). "
                    f"{_silent_hint}"
                )
            else:
                agent._buffer_status(
                    f"⚠️ No response from provider for {int(_elapsed)}s "
                    f"(non-streaming, model: {api_kwargs.get('model', 'unknown')}). "
                    f"Aborting call."
                )
            try:
                if agent.api_mode == "anthropic_messages":
                    agent._anthropic_client.close()
                    agent._rebuild_anthropic_client()
                else:
                    request.close("stale_call_kill")
            except Exception:
                pass
            agent._touch_activity(
                f"stale non-streaming call killed after {int(_elapsed)}s"
            )
            # Wait briefly for the thread to notice the closed connection.
            t.join(timeout=2.0)
            if result["error"] is None and result["response"] is None:
                if _silent_hint:
                    result["error"] = TimeoutError(
                        f"Non-streaming API call timed out after {int(_elapsed)}s "
                        f"with no response (threshold: {int(_stale_timeout)}s). "
                        f"{_silent_hint}"
                    )
                else:
                    result["error"] = TimeoutError(
                        f"Non-streaming API call timed out after {int(_elapsed)}s "
                        f"with no response (threshold: {int(_stale_timeout)}s)"
                    )
            break

        if agent._interrupt_requested:
            # Force-close the in-flight worker-local HTTP connection to stop
            # token generation without poisoning the shared client used to
            # seed future retries.
            try:
                if agent.api_mode == "anthropic_messages":
                    agent._anthropic_client.close()
                    agent._rebuild_anthropic_client()
                else:
                    request.close("interrupt_abort")
            except Exception:
                pass
            raise InterruptedError("Agent interrupted during API call")
    if result["error"] is not None:
        raise result["error"]
    return result["response"]



def build_api_kwargs(agent, api_messages: list) -> dict:
    """Build the keyword arguments dict for the active API mode."""
    tools_for_api = agent.tools

    if agent.api_mode == "anthropic_messages":
        _transport = agent._get_transport()
        anthropic_messages = agent._prepare_anthropic_messages_for_api(api_messages)
        ctx_len = getattr(agent, "context_compressor", None)
        ctx_len = ctx_len.context_length if ctx_len else None
        ephemeral_out = getattr(agent, "_ephemeral_max_output_tokens", None)
        if ephemeral_out is not None:
            agent._ephemeral_max_output_tokens = None  # consume immediately
        return _transport.build_kwargs(
            model=agent.model,
            messages=anthropic_messages,
            tools=tools_for_api,
            max_tokens=ephemeral_out if ephemeral_out is not None else agent.max_tokens,
            reasoning_config=agent.reasoning_config,
            is_oauth=agent._is_anthropic_oauth,
            preserve_dots=agent._anthropic_preserve_dots(),
            context_length=ctx_len,
            base_url=getattr(agent, "_anthropic_base_url", None),
            fast_mode=(agent.request_overrides or {}).get("speed") == "fast",
            drop_context_1m_beta=bool(getattr(agent, "_oauth_1m_beta_disabled", False)),
        )

    # AWS Bedrock native Converse API — bypasses the OpenAI client entirely.
    # The adapter handles message/tool conversion and boto3 calls directly.
    if agent.api_mode == "bedrock_converse":
        _bt = agent._get_transport()
        region = getattr(agent, "_bedrock_region", None) or "us-east-1"
        guardrail = getattr(agent, "_bedrock_guardrail_config", None)
        return _bt.build_kwargs(
            model=agent.model,
            messages=api_messages,
            tools=tools_for_api,
            max_tokens=agent.max_tokens or 4096,
            region=region,
            guardrail_config=guardrail,
        )

    if agent.api_mode == "codex_responses":
        _ct = agent._get_transport()
        is_github_responses = (
            base_url_host_matches(agent.base_url, "models.github.ai")
            or base_url_host_matches(agent.base_url, "api.githubcopilot.com")
        )
        is_codex_backend = (
            agent.provider == "openai-codex"
            or (
                agent._base_url_hostname == "chatgpt.com"
                and "/backend-api/codex" in agent._base_url_lower
            )
        )
        is_xai_responses = agent.provider in {"xai", "xai-oauth"} or agent._base_url_hostname == "api.x.ai"
        _msgs_for_codex = agent._prepare_messages_for_non_vision_model(api_messages)

        # xAI's /responses endpoint rejects ``pattern`` and ``format`` keywords
        # in tool schemas (HTTP 400 "Invalid arguments passed to the model").
        # Most commonly hit when MCP-derived tools carry JSON Schema validation
        # keywords through. Strip them before building kwargs. See #27197.
        # It also rejects ``enum`` values containing ``/`` (HuggingFace IDs
        # like ``Qwen/Qwen3.5-0.8B`` shipped by MCP servers) — same 400 with
        # the same opaque message; strip those enums too.
        #
        # Deep-copy ``tools_for_api`` before sanitizing: the sanitizers
        # mutate in place (documented contract on ``strip_slash_enum`` /
        # ``strip_pattern_and_format``), and ``tools_for_api`` is a direct
        # reference to ``agent.tools``.  Without the copy, the first xAI
        # request permanently strips constraints from the shared per-agent
        # tool registry — every subsequent non-xAI call from the same
        # agent (auxiliary task routed to Anthropic, OpenRouter fallback,
        # main-model swap) sees the already-stripped schema.  See #27907.
        if is_xai_responses:
            try:
                import copy as _copy
                from tools.schema_sanitizer import (
                    strip_pattern_and_format,
                    strip_slash_enum,
                )
                tools_for_api = _copy.deepcopy(tools_for_api)
                tools_for_api, _ = strip_pattern_and_format(tools_for_api)
                tools_for_api, _ = strip_slash_enum(tools_for_api)
            except Exception as exc:
                logger.warning(
                    "%s⚠️ Failed to sanitize tool schemas for xAI: %s",
                    getattr(agent, "log_prefix", ""), exc,
                )

        return _ct.build_kwargs(
            model=agent.model,
            messages=_msgs_for_codex,
            tools=tools_for_api,
            reasoning_config=current_reasoning(agent, keeps_cache=is_codex_backend),
            session_id=getattr(agent, "session_id", None),
            max_tokens=agent.max_tokens,
            timeout=agent._resolved_api_call_timeout(),
            request_overrides=agent.request_overrides,
            is_github_responses=is_github_responses,
            is_codex_backend=is_codex_backend,
            system_prompt_as_message=getattr(agent, "_codex_system_prompt_as_message", False),
            is_xai_responses=is_xai_responses,
            github_reasoning_extra=agent._github_models_reasoning_extra_body() if is_github_responses else None,
            replay_encrypted_reasoning=bool(
                getattr(agent, "_codex_reasoning_replay_enabled", True)
            ),
        )

    # ── chat_completions (default) ─────────────────────────────────────
    _ct = agent._get_transport()

    # Provider detection flags
    _is_qwen = agent._is_qwen_portal()
    _is_or = agent._is_openrouter_url()
    _is_gh = (
        base_url_host_matches(agent._base_url_lower, "models.github.ai")
        or base_url_host_matches(agent._base_url_lower, "api.githubcopilot.com")
    )
    _is_nvidia = "integrate.api.nvidia.com" in agent._base_url_lower
    _is_kimi = (
        base_url_host_matches(agent.base_url, "api.kimi.com")
        or base_url_host_matches(agent.base_url, "moonshot.ai")
        or base_url_host_matches(agent.base_url, "moonshot.cn")
    )
    _is_tokenhub = base_url_host_matches(agent._base_url_lower, "tokenhub.tencentmaas.com")
    _is_lmstudio = (agent.provider or "").strip().lower() == "lmstudio"

    # Temperature: _fixed_temperature_for_model may return OMIT_TEMPERATURE
    # sentinel (temperature omitted entirely), a numeric override, or None.
    try:
        from agent.auxiliary_client import _fixed_temperature_for_model, OMIT_TEMPERATURE
        _ft = _fixed_temperature_for_model(agent.model, agent.base_url)
        _omit_temp = _ft is OMIT_TEMPERATURE
        _fixed_temp = _ft if not _omit_temp else None
    except Exception:
        _omit_temp = False
        _fixed_temp = None

    # Provider preferences (OpenRouter-style)
    _prefs: Dict[str, Any] = {}
    if agent.providers_allowed:
        _prefs["only"] = agent.providers_allowed
    if agent.providers_ignored:
        _prefs["ignore"] = agent.providers_ignored
    if agent.providers_order:
        _prefs["order"] = agent.providers_order
    if agent.provider_sort:
        _prefs["sort"] = agent.provider_sort
    if agent.provider_require_parameters:
        _prefs["require_parameters"] = True
    if agent.provider_data_collection:
        _prefs["data_collection"] = agent.provider_data_collection

    # Claude max-output override on aggregators
    _ant_max = None
    if _is_or and "claude" in (agent.model or "").lower():
        try:
            from agent.anthropic_adapter import _get_anthropic_max_output
            _ant_max = _get_anthropic_max_output(agent.model)
        except Exception:
            pass

    # Qwen session metadata
    _qwen_meta = None
    if _is_qwen:
        _qwen_meta = {
            "sessionId": agent.session_id or "janus",
            "promptId": str(uuid.uuid4()),
        }

    # ── Provider profile path (registered providers) ───────────────────
    # Profiles handle per-provider quirks via hooks. When a profile is
    # found, delegate fully; otherwise fall through to the legacy flag path.
    try:
        from providers import get_provider_profile
        _profile = get_provider_profile(agent.provider)
    except Exception:
        _profile = None

    if _profile:
        _ephemeral_out = getattr(agent, "_ephemeral_max_output_tokens", None)
        if _ephemeral_out is not None:
            agent._ephemeral_max_output_tokens = None

        # Strip image parts for non-vision models that have provider profiles
        # (e.g. DeepSeek, Kimi). The legacy path below already does this, but
        # registered providers with profiles were bypassing the strip.
        api_messages = agent._prepare_messages_for_non_vision_model(api_messages)

        return _ct.build_kwargs(
            model=agent.model,
            messages=api_messages,
            tools=tools_for_api,
            base_url=agent.base_url,
            timeout=agent._resolved_api_call_timeout(),
            max_tokens=agent.max_tokens,
            ephemeral_max_output_tokens=_ephemeral_out,
            max_tokens_param_fn=agent._max_tokens_param,
            reasoning_config=agent.reasoning_config,
            request_overrides=agent.request_overrides,
            session_id=getattr(agent, "session_id", None),
            provider_profile=_profile,
            ollama_num_ctx=agent._ollama_num_ctx,
            # Context forwarded to profile hooks:
            provider_preferences=_prefs or None,
            openrouter_min_coding_score=agent.openrouter_min_coding_score,
            anthropic_max_output=_ant_max,
            supports_reasoning=agent._supports_reasoning_extra_body(),
            qwen_session_metadata=_qwen_meta,
        )

    # ── Legacy flag path ────────────────────────────────────────────
    # Reached only when get_provider_profile() returns None — i.e. a
    # completely unknown provider not in providers/ registry.
    _ephemeral_out = getattr(agent, "_ephemeral_max_output_tokens", None)
    if _ephemeral_out is not None:
        agent._ephemeral_max_output_tokens = None

    # Strip image parts for non-vision models (no-op when vision-capable).
    _msgs_for_chat = agent._prepare_messages_for_non_vision_model(api_messages)

    return _ct.build_kwargs(
        model=agent.model,
        messages=_msgs_for_chat,
        tools=tools_for_api,
        base_url=agent.base_url,
        timeout=agent._resolved_api_call_timeout(),
        max_tokens=agent.max_tokens,
        ephemeral_max_output_tokens=_ephemeral_out,
        max_tokens_param_fn=agent._max_tokens_param,
        reasoning_config=agent.reasoning_config,
        request_overrides=agent.request_overrides,
        session_id=getattr(agent, "session_id", None),
        model_lower=(agent.model or "").lower(),
        is_openrouter=_is_or,
        is_qwen_portal=_is_qwen,
        is_github_models=_is_gh,
        is_nvidia_nim=_is_nvidia,
        is_kimi=_is_kimi,
        is_tokenhub=_is_tokenhub,
        is_lmstudio=_is_lmstudio,
        is_custom_provider=agent.provider == "custom",
        ollama_num_ctx=agent._ollama_num_ctx,
        provider_preferences=_prefs or None,
        openrouter_min_coding_score=agent.openrouter_min_coding_score,
        qwen_prepare_fn=agent._qwen_prepare_chat_messages if _is_qwen else None,
        qwen_prepare_inplace_fn=agent._qwen_prepare_chat_messages_inplace if _is_qwen else None,
        qwen_session_metadata=_qwen_meta,
        fixed_temperature=_fixed_temp,
        omit_temperature=_omit_temp,
        supports_reasoning=agent._supports_reasoning_extra_body(),
        github_reasoning_extra=agent._github_models_reasoning_extra_body() if _is_gh else None,
        lmstudio_reasoning_options=agent._lmstudio_reasoning_options_cached() if _is_lmstudio else None,
        anthropic_max_output=_ant_max,
        provider_name=agent.provider,
    )



def build_assistant_message(agent, assistant_message, finish_reason: str) -> dict:
    """Build a normalized assistant message dict from an API response message.

    Handles reasoning extraction, reasoning_details, and optional tool_calls
    so both the tool-call path and the final-response path share one builder.
    """
    assistant_tool_calls = getattr(assistant_message, "tool_calls", None)
    reasoning_text = agent._extract_reasoning(assistant_message)
    _from_structured = bool(reasoning_text)

    # Fallback: extract inline <think> blocks from content when no structured
    # reasoning fields are present (some models/providers embed thinking
    # directly in the content rather than returning separate API fields).
    if not reasoning_text:
        content = assistant_message.content or ""
        think_blocks = re.findall(r'<think>(.*?)</think>', content, flags=re.DOTALL)
        if think_blocks:
            combined = "\n\n".join(b.strip() for b in think_blocks if b.strip())
            reasoning_text = combined or None

    if reasoning_text and agent.verbose_logging:
        logging.debug(f"Captured reasoning ({len(reasoning_text)} chars): {reasoning_text}")

    if reasoning_text and agent.reasoning_callback:
        # Skip callback when streaming is active — reasoning was already
        # displayed during the stream via one of two paths:
        #   (a) _fire_reasoning_delta (structured reasoning_content deltas)
        #   (b) _stream_delta tag extraction (<think>/<REASONING_SCRATCHPAD>)
        # When streaming is NOT active, always fire so non-streaming modes
        # (gateway, batch, quiet) still get reasoning.
        # Any reasoning that wasn't shown during streaming is caught by the
        # CLI post-response display fallback (cli.py _reasoning_shown_this_turn).
        if not agent.stream_delta_callback and not agent._stream_callback:
            try:
                agent.reasoning_callback(reasoning_text)
            except Exception:
                pass

    # Sanitize surrogates from API response — some models (e.g. Kimi/GLM via Ollama)
    # can return invalid surrogate code points that crash json.dumps() on persist.
    _raw_content = assistant_message.content or ""
    _san_content = _sanitize_surrogates(_raw_content)
    if reasoning_text:
        reasoning_text = _sanitize_surrogates(reasoning_text)

    # Strip inline reasoning tags (<think>…</think> etc.) from the stored
    # assistant content.  Reasoning was already captured into
    # ``reasoning_text`` above (either from structured fields or the
    # inline-block fallback), so the raw tags in content are redundant.
    # Leaving them in place caused reasoning to leak to messaging
    # platforms (#8878, #9568), inflate context on subsequent turns
    # (#9306 observed 16% content-size reduction on a real MiniMax
    # session), and pollute generated session titles.  One strip at the
    # storage boundary cleans content for every downstream consumer:
    # API replay, session transcript, gateway delivery, CLI display,
    # compression, title generation.
    if isinstance(_san_content, str) and _san_content:
        _san_content = agent._strip_think_blocks(_san_content).strip()

    # Defence-in-depth: redact credentials (PATs, API keys, Bearer tokens)
    # from assistant content BEFORE the message enters conversation history.
    # If the model accidentally inlines a secret in its natural-language
    # response, catch it here at the persistence boundary so it never
    # reaches state.db, session_*.json, gateway delivery, or compression.
    # Respects JANUS_REDACT_SECRETS via redact_sensitive_text — no-op
    # when disabled. (#19798)
    if isinstance(_san_content, str) and _san_content:
        from agent.redact import redact_sensitive_text
        _san_content = redact_sensitive_text(_san_content)

    msg = {
        "role": "assistant",
        "content": _san_content,
        "reasoning": reasoning_text,
        "finish_reason": finish_reason,
    }

    raw_reasoning_content = getattr(assistant_message, "reasoning_content", None)
    if raw_reasoning_content is None and hasattr(assistant_message, "model_extra"):
        model_extra = getattr(assistant_message, "model_extra", None) or {}
        if isinstance(model_extra, dict) and "reasoning_content" in model_extra:
            raw_reasoning_content = model_extra["reasoning_content"]
    if raw_reasoning_content is not None:
        msg["reasoning_content"] = _sanitize_surrogates(raw_reasoning_content)
    elif assistant_tool_calls and agent._needs_thinking_reasoning_pad():
        # DeepSeek v4 thinking mode and Kimi / Moonshot thinking mode
        # both require reasoning_content on every assistant tool-call
        # message. Without it, replaying the persisted message causes
        # HTTP 400 ("The reasoning_content in the thinking mode must
        # be passed back to the API"). Include streamed reasoning
        # text when captured; otherwise pad with a single space —
        # DeepSeek V4 Pro tightened validation and rejects empty
        # string ("The reasoning content in the thinking mode must
        # be passed back to the API"). A space satisfies non-empty
        # checks everywhere without leaking fabricated reasoning.
        # Refs #15250, #17400, #17341.
        msg["reasoning_content"] = reasoning_text or " "

    # Additive fallback (refs #16844, #16884). Streaming-only providers
    # (glm, MiniMax, gpt-5.x via aigw, Anthropic via openai-compat shims)
    # accumulate reasoning through ``delta.reasoning_content`` chunks
    # but never land it on the message object as a top-level attribute,
    # so neither branch above fires and the chain-of-thought is stored
    # only under the internal ``reasoning`` key. When the user later
    # replays that history through a DeepSeek-v4 / Kimi thinking model,
    # the missing ``reasoning_content`` causes HTTP 400 ("The
    # reasoning_content in the thinking mode must be passed back to the
    # API.").
    #
    # Promote the already-sanitized streamed ``reasoning_text`` to
    # ``reasoning_content`` at write time, but ONLY when no prior branch
    # already set it AND we actually captured reasoning text. This
    # preserves every existing behavior:
    #   - SDK-exposed ``reasoning_content`` (OpenAI/Moonshot/DeepSeek SDK)
    #     still wins.
    #   - DeepSeek tool-call ""-pad (#15250) still fires.
    #   - Non-thinking turns with no reasoning leave the field absent,
    #     so ``_copy_reasoning_content_for_api``'s cross-provider leak
    #     guard (#15748) and ``reasoning``→``reasoning_content``
    #     promotion tiers still apply at replay time.
    if "reasoning_content" not in msg and reasoning_text:
        msg["reasoning_content"] = reasoning_text

    if hasattr(assistant_message, 'reasoning_details') and assistant_message.reasoning_details:
        # Pass reasoning_details back unmodified so providers (OpenRouter,
        # Anthropic, OpenAI) can maintain reasoning continuity across turns.
        # Each provider may include opaque fields (signature, encrypted_content)
        # that must be preserved exactly.
        raw_details = assistant_message.reasoning_details
        preserved = []
        for d in raw_details:
            if isinstance(d, dict):
                preserved.append(d)
            elif hasattr(d, "__dict__"):
                preserved.append(d.__dict__)
            elif hasattr(d, "model_dump"):
                preserved.append(d.model_dump())
        if preserved:
            msg["reasoning_details"] = preserved

    # Codex Responses API: preserve encrypted reasoning items for
    # multi-turn continuity. These get replayed as input on the next turn.
    codex_items = getattr(assistant_message, "codex_reasoning_items", None)
    if codex_items:
        msg["codex_reasoning_items"] = codex_items

    # Codex Responses API: preserve exact assistant message items (with
    # id/phase) so follow-up turns can replay structured items instead of
    # flattening to plain text. This is required for prefix cache hits.
    codex_message_items = getattr(assistant_message, "codex_message_items", None)
    if codex_message_items:
        msg["codex_message_items"] = codex_message_items

    if assistant_tool_calls:
        tool_calls = []
        for tool_call in assistant_tool_calls:
            raw_id = getattr(tool_call, "id", None)
            call_id = getattr(tool_call, "call_id", None)
            if not isinstance(call_id, str) or not call_id.strip():
                embedded_call_id, _ = agent._split_responses_tool_id(raw_id)
                call_id = embedded_call_id
            if not isinstance(call_id, str) or not call_id.strip():
                if isinstance(raw_id, str) and raw_id.strip():
                    call_id = raw_id.strip()
                else:
                    _fn = getattr(tool_call, "function", None)
                    _fn_name = getattr(_fn, "name", "") if _fn else ""
                    _fn_args = getattr(_fn, "arguments", "{}") if _fn else "{}"
                    call_id = agent._deterministic_call_id(_fn_name, _fn_args, len(tool_calls))
            call_id = call_id.strip()

            response_item_id = getattr(tool_call, "response_item_id", None)
            if not isinstance(response_item_id, str) or not response_item_id.strip():
                _, embedded_response_item_id = agent._split_responses_tool_id(raw_id)
                response_item_id = embedded_response_item_id

            response_item_id = agent._derive_responses_function_call_id(
                call_id,
                response_item_id if isinstance(response_item_id, str) else None,
            )

            tc_dict = {
                "id": call_id,
                "call_id": call_id,
                "response_item_id": response_item_id,
                "type": tool_call.type,
                "function": {
                    "name": tool_call.function.name,
                    "arguments": tool_call.function.arguments
                },
            }
            # Defence-in-depth: redact credentials from tool call arguments
            # before they enter conversation history. Tool execution uses the
            # raw API response object, not this dict, so redacting the
            # persisted shape is safe and only affects storage. Catches the
            # case where a model accidentally inlines a secret into a tool
            # call (e.g. `terminal(command="curl -H 'Authorization: Bearer
            # sk-...'")`). (#19798)
            if isinstance(tc_dict["function"]["arguments"], str):
                from agent.redact import redact_sensitive_text
                tc_dict["function"]["arguments"] = redact_sensitive_text(
                    tc_dict["function"]["arguments"]
                )
            # Preserve extra_content (e.g. Gemini thought_signature) so it
            # is sent back on subsequent API calls.  Without this, Gemini 3
            # thinking models reject the request with a 400 error.
            extra = getattr(tool_call, "extra_content", None)
            if extra is not None:
                if hasattr(extra, "model_dump"):
                    extra = extra.model_dump()
                tc_dict["extra_content"] = extra
            tool_calls.append(tc_dict)
        msg["tool_calls"] = tool_calls

    return msg



def try_activate_fallback(agent, reason: "FailoverReason | None" = None) -> bool:
    """Switch to the next fallback model/provider in the chain.

    Called when the current model is failing after retries.  Swaps the
    OpenAI client, model slug, and provider in-place so the retry loop
    can continue with the new backend.  Advances through the chain on
    each call; returns False when exhausted.

    Uses the centralized provider router (resolve_provider_client) for
    auth resolution and client construction — no duplicated provider→key
    mappings.
    """
    if reason in {FailoverReason.rate_limit, FailoverReason.billing}:
        # Only start cooldown when leaving the primary provider.  If we're
        # already on a fallback and chain-switching, the primary wasn't the
        # source of the 429 so the cooldown should not be reset/extended.
        fallback_already_active = bool(getattr(agent, "_fallback_activated", False))
        current_provider = (getattr(agent, "provider", "") or "").strip().lower()
        primary_provider = ((agent._primary_runtime or {}).get("provider") or "").strip().lower()
        if (not fallback_already_active) or (primary_provider and current_provider == primary_provider):
            agent._rate_limited_until = time.monotonic() + 60
    if agent._fallback_index >= len(agent._fallback_chain):
        return False

    fb = agent._fallback_chain[agent._fallback_index]
    agent._fallback_index += 1
    fb_provider = (fb.get("provider") or "").strip().lower()
    fb_model = (fb.get("model") or "").strip()
    if not fb_provider or not fb_model:
        return agent._try_activate_fallback()  # skip invalid, try next

    # Free-tier presets that may train on inputs run only with consent
    # (janus_cli/free_fallback.py). Entries the user picked themselves are
    # never affected.
    if fb.get("free_preset"):
        from janus_cli.free_fallback import free_entry_allowed
        if not free_entry_allowed(fb):
            logger.info(
                "Fallback skip: free tier %s/%s may train on inputs and was not allowed",
                fb_provider, fb_model,
            )
            return agent._try_activate_fallback()

    # Skip entries that resolve to the current (provider, model) — falling
    # back to the same backend that just failed loops the failure. Compare
    # base_url too so two distinct custom_providers entries pointing at the
    # same shim/proxy URL also dedup. See issue #22548.
    current_provider = (getattr(agent, "provider", "") or "").strip().lower()
    current_model = (getattr(agent, "model", "") or "").strip()
    current_base_url = str(getattr(agent, "base_url", "") or "").rstrip("/").lower()
    fb_base_url_for_dedup = (fb.get("base_url") or "").strip().rstrip("/").lower()
    if fb_provider == current_provider and fb_model == current_model:
        logger.warning(
            "Fallback skip: chain entry %s/%s matches current provider/model",
            fb_provider, fb_model,
        )
        return agent._try_activate_fallback()
    if (
        fb_base_url_for_dedup
        and current_base_url
        and fb_base_url_for_dedup == current_base_url
        and fb_model == current_model
    ):
        logger.warning(
            "Fallback skip: chain entry base_url %s matches current backend",
            fb_base_url_for_dedup,
        )
        return agent._try_activate_fallback()

    # Use centralized router for client construction.
    # raw_codex=True because the main agent needs direct responses.stream()
    # access for Codex providers.
    try:
        from agent.auxiliary_client import resolve_provider_client
        # Pass base_url and api_key from fallback config so custom
        # endpoints (e.g. Ollama Cloud) resolve correctly instead of
        # falling through to OpenRouter defaults.
        fb_base_url_hint = (fb.get("base_url") or "").strip() or None
        fb_api_key_hint = (fb.get("api_key") or "").strip() or None
        if not fb_api_key_hint:
            # key_env and api_key_env are both documented aliases (see
            # _normalize_custom_provider_entry in janus_cli/config.py).
            fb_key_env = (fb.get("key_env") or fb.get("api_key_env") or "").strip()
            if fb_key_env:
                fb_api_key_hint = os.getenv(fb_key_env, "").strip() or None
        # For Ollama Cloud endpoints, pull OLLAMA_API_KEY from env
        # when no explicit key is in the fallback config. Host match
        # (not substring) — see GHSA-76xc-57q6-vm5m.
        if fb_base_url_hint and base_url_host_matches(fb_base_url_hint, "ollama.com") and not fb_api_key_hint:
            fb_api_key_hint = os.getenv("OLLAMA_API_KEY") or None
        fb_client, _resolved_fb_model = resolve_provider_client(
            fb_provider, model=fb_model, raw_codex=True,
            explicit_base_url=fb_base_url_hint,
            explicit_api_key=fb_api_key_hint)
        if fb_client is None:
            logger.warning(
                "Fallback to %s failed: provider not configured",
                fb_provider)
            return agent._try_activate_fallback()  # try next in chain
        try:
            from janus_cli.model_normalize import normalize_model_for_provider

            fb_model = normalize_model_for_provider(fb_model, fb_provider)
        except Exception as _norm_err:
            logger.warning(
                "Could not normalize fallback model %r for provider %r: %s",
                fb_model, fb_provider, _norm_err,
            )

        # Determine api_mode from provider / base URL / model
        fb_api_mode = "chat_completions"
        fb_base_url = str(fb_client.base_url)
        _fb_is_azure = agent._is_azure_openai_url(fb_base_url)
        if fb_provider == "openai-codex":
            fb_api_mode = "codex_responses"
        elif fb_provider == "anthropic" or fb_base_url.rstrip("/").lower().endswith("/anthropic"):
            fb_api_mode = "anthropic_messages"
        elif _fb_is_azure:
            # Azure OpenAI serves gpt-5.x on /chat/completions — does NOT
            # support the Responses API. Stay on chat_completions.
            fb_api_mode = "chat_completions"
        elif agent._is_direct_openai_url(fb_base_url):
            fb_api_mode = "codex_responses"
        elif agent._provider_model_requires_responses_api(
            fb_model,
            provider=fb_provider,
        ):
            # GPT-5.x models usually need Responses API, but keep
            # provider-specific exceptions like Copilot gpt-5-mini on
            # chat completions.
            fb_api_mode = "codex_responses"
        elif fb_provider == "bedrock" or (
            base_url_hostname(fb_base_url).startswith("bedrock-runtime.")
            and base_url_host_matches(fb_base_url, "amazonaws.com")
        ):
            fb_api_mode = "bedrock_converse"

        old_model = agent.model

        # Clear the per-config context_length override so the fallback
        # model's actual context window is resolved instead of inheriting
        # the stale value from the previous model.  See #22387.
        agent._config_context_length = None
        agent.model = fb_model
        agent.provider = fb_provider
        agent.base_url = fb_base_url
        agent.api_mode = fb_api_mode
        if hasattr(agent, "_transport_cache"):
            agent._transport_cache.clear()
        agent._fallback_activated = True

        # Clear the credential pool when the fallback provider doesn't match
        # the pool's provider.  The pool was seeded for the primary provider;
        # leaving it attached means downstream recovery (rate_limit / billing /
        # auth) calls ``_swap_credential`` with a primary entry which overwrites
        # the agent's ``base_url`` back to the primary's endpoint — every
        # fallback request then 404s against the wrong host.  See #33163.
        # When the fallback shares the pool's provider (e.g. both openrouter
        # entries with different routing) the pool is preserved.
        _existing_pool = getattr(agent, "_credential_pool", None)
        if _existing_pool is not None:
            _pool_provider = (getattr(_existing_pool, "provider", "") or "").strip().lower()
            if _pool_provider and _pool_provider != fb_provider:
                logger.info(
                    "Fallback to %s/%s: clearing primary credential pool "
                    "(pool_provider=%s) to prevent cross-provider contamination",
                    fb_provider, fb_model, _pool_provider,
                )
                agent._credential_pool = None

        # Honor per-provider / per-model request_timeout_seconds for the
        # fallback target (same knob the primary client uses).  None = use
        # SDK default.
        _fb_timeout = get_provider_request_timeout(fb_provider, fb_model)

        if fb_api_mode == "anthropic_messages":
            # Build native Anthropic client instead of using OpenAI client
            from agent.anthropic_adapter import build_anthropic_client, resolve_anthropic_token, _is_oauth_token
            effective_key = (fb_client.api_key or resolve_anthropic_token() or "") if fb_provider == "anthropic" else (fb_client.api_key or "")
            agent.api_key = effective_key
            agent._anthropic_api_key = effective_key
            agent._anthropic_base_url = fb_base_url
            agent._anthropic_client = build_anthropic_client(
                effective_key, agent._anthropic_base_url, timeout=_fb_timeout,
            )
            agent._is_anthropic_oauth = _is_oauth_token(effective_key) if fb_provider == "anthropic" else False
            agent.client = None
            agent._client_kwargs = {}
        else:
            # Swap OpenAI client and config in-place
            agent.api_key = fb_client.api_key
            agent.client = fb_client
            # Preserve provider-specific headers that
            # resolve_provider_client() may have baked into
            # fb_client via the default_headers kwarg.  The OpenAI
            # SDK stores these in _custom_headers.  Without this,
            # subsequent request-client rebuilds (via
            # _create_request_openai_client) drop the headers,
            # causing 403s from providers like Kimi Coding that
            # require a User-Agent sentinel.
            fb_headers = getattr(fb_client, "_custom_headers", None)
            if not fb_headers:
                fb_headers = getattr(fb_client, "default_headers", None)
            agent._client_kwargs = {
                "api_key": fb_client.api_key,
                "base_url": fb_base_url,
                **({"default_headers": dict(fb_headers)} if fb_headers else {}),
            }
            if _fb_timeout is not None:
                agent._client_kwargs["timeout"] = _fb_timeout
                # Rebuild the shared OpenAI client so the configured
                # timeout takes effect on the very next fallback request,
                # not only after a later credential-rotation rebuild.
                agent._replace_primary_openai_client(reason="fallback_timeout_apply")

        # Re-evaluate prompt caching for the new provider/model
        agent._use_prompt_caching, agent._use_native_cache_layout = (
            agent._anthropic_prompt_cache_policy(
                provider=fb_provider,
                base_url=fb_base_url,
                api_mode=fb_api_mode,
                model=fb_model,
            )
        )

        # LM Studio: preload before probing the fallback's context length.
        agent._ensure_lmstudio_runtime_loaded()

        # Update context compressor limits for the fallback model.
        # Without this, compression decisions use the primary model's
        # context window (e.g. 200K) instead of the fallback's (e.g. 32K),
        # causing oversized sessions to overflow the fallback.
        # Also pass _config_context_length so the explicit config override
        # (model.context_length in config.yaml) is respected — without this,
        # the fallback activation drops to 128K even when config says 204800.
        if hasattr(agent, 'context_compressor') and agent.context_compressor:
            from agent.model_metadata import get_model_context_length
            # ``agent.api_key`` may be callable (Entra ID); the
            # context-length resolver expects a string for live
            # probes. Foundry typically resolves via config/static
            # catalogs anyway, so coerce defensively.
            _fb_ctx_api_key = agent.api_key if isinstance(agent.api_key, str) else ""
            fb_context_length = get_model_context_length(
                agent.model, base_url=agent.base_url,
                api_key=_fb_ctx_api_key, provider=agent.provider,
                config_context_length=getattr(agent, "_config_context_length", None),
                custom_providers=getattr(agent, "_custom_providers", None),
            )
            agent.context_compressor.update_model(
                model=agent.model,
                context_length=fb_context_length,
                base_url=agent.base_url,
                api_key=getattr(agent, "api_key", ""),  # callable preserved → call_llm
                provider=agent.provider,
                api_mode=agent.api_mode,
            )

        agent._buffer_status(
            f"🔄 Primary model failed — switching to fallback: "
            f"{fb_model} via {fb_provider}"
        )
        # The buffered line above is dropped when the turn recovers; a move
        # to a free tier must be visible either way, so warn right now.
        if fb.get("free_preset"):
            from janus_cli.free_fallback import switch_warning
            _free_note = switch_warning(fb)
            if _free_note:
                agent._emit_warning(_free_note)
        logger.info(
            "Fallback activated: %s → %s (%s)",
            old_model, fb_model, fb_provider,
        )
        return True
    except Exception as e:
        logger.error("Failed to activate fallback %s: %s", fb_model, e)
        return agent._try_activate_fallback()  # try next in chain



def handle_max_iterations(agent, messages: list, api_call_count: int) -> str:
    """Request a summary when max iterations are reached. Returns the final response text."""
    print(f"⚠️  Reached maximum iterations ({agent.max_iterations}). Requesting summary...")

    summary_request = (
        "You've reached the maximum number of tool-calling iterations allowed. "
        "Please provide a final response summarizing what you've found and accomplished so far, "
        "without calling any more tools."
    )
    messages.append({"role": "user", "content": summary_request})

    # Cleared only once a summary is appended.  The conversation loop reads
    # it to mark the turn failed: every other exit returns fallback/error
    # text in place of an answer.
    agent._iteration_summary_failed = True

    try:
        # Build API messages, stripping internal-only fields
        # (finish_reason, reasoning) that strict APIs like Mistral reject with 422
        _needs_sanitize = agent._should_sanitize_tool_calls()
        api_messages = []
        for msg in messages:
            api_msg = msg.copy()
            agent._copy_reasoning_content_for_api(msg, api_msg)
            for internal_field in ("reasoning", "finish_reason", "_thinking_prefill"):
                api_msg.pop(internal_field, None)
            # Strict OpenAI-compatible gateways (Fireworks-backed OpenCode Go,
            # Mistral, Moonshot/Kimi) reject any message key outside the Chat
            # Completions schema. The main loop drops these via
            # ChatCompletionsTransport.convert_messages(), but the summary path
            # hand-builds messages and calls chat.completions.create() directly,
            # bypassing the transport — so mirror that sanitization here:
            # tool_name (SQLite FTS bookkeeping), the codex_* reasoning carriers,
            # and every Janus-internal underscore-prefixed scaffolding key.
            for schema_foreign in ("tool_name", "codex_reasoning_items", "codex_message_items"):
                api_msg.pop(schema_foreign, None)
            for internal_key in [k for k in api_msg if isinstance(k, str) and k.startswith("_")]:
                api_msg.pop(internal_key, None)
            if _needs_sanitize:
                agent._sanitize_tool_calls_for_strict_api(api_msg, model=agent.model)
            api_messages.append(api_msg)

        # Same safety net as the main loop: the stored history may hold
        # consecutive user messages (a turn that failed after its question
        # was saved); merge them on this copy only.
        agent._repair_message_sequence(api_messages)

        effective_system = agent._cached_system_prompt or ""
        if agent.ephemeral_system_prompt:
            effective_system = (effective_system + "\n\n" + agent.ephemeral_system_prompt).strip()
        if effective_system:
            api_messages = [{"role": "system", "content": effective_system}] + api_messages
        if agent.prefill_messages:
            sys_offset = 1 if effective_system else 0
            for idx, pfm in enumerate(agent.prefill_messages):
                api_messages.insert(sys_offset + idx, pfm.copy())

        # Same safety net as the main loop: repair tool-call/result
        # pairing before asking for a final summary.  Compression and
        # session resume can leave a tool result whose parent assistant
        # tool_call was summarized away; Responses API rejects that as
        # "No tool call found for function call output".
        api_messages = agent._sanitize_api_messages(api_messages)

        # Same safety net as the main loop: drop thinking-only assistant
        # turns so Anthropic-family providers don't 400 the summary call.
        api_messages = agent._drop_thinking_only_and_merge_users(api_messages)

        summary_extra_body = {}
        try:
            from agent.auxiliary_client import _fixed_temperature_for_model, OMIT_TEMPERATURE as _OMIT_TEMP
        except Exception:
            _fixed_temperature_for_model = None
            _OMIT_TEMP = None
        _raw_summary_temp = (
            _fixed_temperature_for_model(agent.model, agent.base_url)
            if _fixed_temperature_for_model is not None
            else None
        )
        _omit_summary_temperature = _raw_summary_temp is _OMIT_TEMP
        _summary_temperature = None if _omit_summary_temperature else _raw_summary_temp
        # LM Studio uses top-level `reasoning_effort` (not extra_body.reasoning).
        # Mirror ChatCompletionsTransport.build_kwargs() so the summary path
        # — which calls chat.completions.create() directly without going
        # through the transport — sends the same shape the transport does.
        _is_lmstudio_summary = (
            (agent.provider or "").strip().lower() == "lmstudio"
            and agent._supports_reasoning_extra_body()
        )
        _lm_reasoning_effort: str | None = (
            agent._resolve_lmstudio_summary_reasoning_effort()
            if _is_lmstudio_summary else None
        )
        if not _is_lmstudio_summary and agent._supports_reasoning_extra_body():
            if agent.reasoning_config is not None:
                summary_extra_body["reasoning"] = agent.reasoning_config
            else:
                summary_extra_body["reasoning"] = {
                    "enabled": True,
                    "effort": "medium"
                }

        if agent.api_mode == "codex_responses":
            codex_kwargs = agent._build_api_kwargs(api_messages)
            codex_kwargs.pop("tools", None)
            summary_response = agent._run_codex_stream(codex_kwargs)
            _ct_sum = agent._get_transport()
            _cnr_sum = _ct_sum.normalize_response(summary_response)
            final_response = (_cnr_sum.content or "").strip()
        else:
            summary_kwargs = {
                "model": agent.model,
                "messages": api_messages,
            }
            if _summary_temperature is not None:
                summary_kwargs["temperature"] = _summary_temperature
            if agent.max_tokens is not None:
                summary_kwargs.update(agent._max_tokens_param(agent.max_tokens))
            if _lm_reasoning_effort is not None:
                summary_kwargs["reasoning_effort"] = _lm_reasoning_effort

            # Include provider routing preferences
            provider_preferences = {}
            if agent.providers_allowed:
                provider_preferences["only"] = agent.providers_allowed
            if agent.providers_ignored:
                provider_preferences["ignore"] = agent.providers_ignored
            if agent.providers_order:
                provider_preferences["order"] = agent.providers_order
            if agent.provider_sort:
                provider_preferences["sort"] = agent.provider_sort
            if provider_preferences and (
                (agent.provider or "").strip().lower() == "openrouter"
                or agent._is_openrouter_url()
            ):
                summary_extra_body["provider"] = provider_preferences

            # Pareto Code router plugin — model-gated. Same shape as
            # the main-loop emission so summary calls on
            # openrouter/pareto-code respect the user's coding-score floor.
            if (
                agent.model == "openrouter/pareto-code"
                and (
                    (agent.provider or "").strip().lower() == "openrouter"
                    or agent._is_openrouter_url()
                )
                and agent.openrouter_min_coding_score is not None
                and agent.openrouter_min_coding_score != ""
            ):
                try:
                    _ps = float(agent.openrouter_min_coding_score)
                except (TypeError, ValueError):
                    _ps = None
                if _ps is not None and 0.0 <= _ps <= 1.0:
                    summary_extra_body["plugins"] = [
                        {"id": "pareto-router", "min_coding_score": _ps}
                    ]

            if summary_extra_body:
                summary_kwargs["extra_body"] = summary_extra_body

            if agent.api_mode == "anthropic_messages":
                _tsum = agent._get_transport()
                _ant_kw = _tsum.build_kwargs(model=agent.model, messages=api_messages, tools=None,
                               max_tokens=agent.max_tokens, reasoning_config=agent.reasoning_config,
                               is_oauth=agent._is_anthropic_oauth,
                               preserve_dots=agent._anthropic_preserve_dots())
                summary_response = agent._anthropic_messages_create(_ant_kw)
                _summary_result = _tsum.normalize_response(summary_response, strip_tool_prefix=agent._is_anthropic_oauth)
                final_response = (_summary_result.content or "").strip()
            else:
                summary_response = agent._ensure_primary_openai_client(reason="iteration_limit_summary").chat.completions.create(**summary_kwargs)
                _summary_result = agent._get_transport().normalize_response(summary_response)
                final_response = (_summary_result.content or "").strip()

        if final_response:
            if "<think>" in final_response:
                final_response = re.sub(r'<think>.*?</think>\s*', '', final_response, flags=re.DOTALL).strip()
            if final_response:
                messages.append({"role": "assistant", "content": final_response})
                agent._iteration_summary_failed = False
            else:
                final_response = "I reached the iteration limit and couldn't generate a summary."
        else:
            # Retry summary generation
            if agent.api_mode == "codex_responses":
                codex_kwargs = agent._build_api_kwargs(api_messages)
                codex_kwargs.pop("tools", None)
                retry_response = agent._run_codex_stream(codex_kwargs)
                _ct_retry = agent._get_transport()
                _cnr_retry = _ct_retry.normalize_response(retry_response)
                final_response = (_cnr_retry.content or "").strip()
            elif agent.api_mode == "anthropic_messages":
                _tretry = agent._get_transport()
                _ant_kw2 = _tretry.build_kwargs(model=agent.model, messages=api_messages, tools=None,
                                is_oauth=agent._is_anthropic_oauth,
                                max_tokens=agent.max_tokens, reasoning_config=agent.reasoning_config,
                                preserve_dots=agent._anthropic_preserve_dots())
                retry_response = agent._anthropic_messages_create(_ant_kw2)
                _retry_result = _tretry.normalize_response(retry_response, strip_tool_prefix=agent._is_anthropic_oauth)
                final_response = (_retry_result.content or "").strip()
            else:
                summary_kwargs = {
                    "model": agent.model,
                    "messages": api_messages,
                }
                if _summary_temperature is not None:
                    summary_kwargs["temperature"] = _summary_temperature
                if agent.max_tokens is not None:
                    summary_kwargs.update(agent._max_tokens_param(agent.max_tokens))
                if _lm_reasoning_effort is not None:
                    summary_kwargs["reasoning_effort"] = _lm_reasoning_effort
                if summary_extra_body:
                    summary_kwargs["extra_body"] = summary_extra_body

                summary_response = agent._ensure_primary_openai_client(reason="iteration_limit_summary_retry").chat.completions.create(**summary_kwargs)
                _retry_result = agent._get_transport().normalize_response(summary_response)
                final_response = (_retry_result.content or "").strip()

            if final_response:
                if "<think>" in final_response:
                    final_response = re.sub(r'<think>.*?</think>\s*', '', final_response, flags=re.DOTALL).strip()
                if final_response:
                    messages.append({"role": "assistant", "content": final_response})
                    agent._iteration_summary_failed = False
                else:
                    final_response = "I reached the iteration limit and couldn't generate a summary."
            else:
                final_response = "I reached the iteration limit and couldn't generate a summary."

    except Exception as e:
        logger.warning(f"Failed to get summary response: {e}")
        final_response = f"I reached the maximum iterations ({agent.max_iterations}) but couldn't summarize. Error: {str(e)}"

    return final_response



def cleanup_task_resources(agent, task_id: str) -> None:
    """Clean up VM and browser resources for a given task.

    Skips ``cleanup_vm`` when the active terminal environment is marked
    persistent (``persistent_filesystem=True``) so that long-lived sandbox
    containers survive between turns. The idle reaper in
    ``terminal_tool._cleanup_inactive_envs`` still tears them down once
    ``terminal.lifetime_seconds`` is exceeded. Non-persistent backends are
    torn down per-turn as before to prevent resource leakage (the original
    intent of this hook for the Morph backend, see commit fbd3a2fd).
    """
    try:
        if is_persistent_env(task_id):
            if agent.verbose_logging:
                logging.debug(
                    f"Skipping per-turn cleanup_vm for persistent env {task_id}; "
                    f"idle reaper will handle it."
                )
        else:
            _ra().cleanup_vm(task_id)
    except Exception as e:
        if agent.verbose_logging:
            logger.warning(f"Failed to cleanup VM for task {task_id}: {e}")
    try:
        _ra().cleanup_browser(task_id)
    except Exception as e:
        if agent.verbose_logging:
            logger.warning(f"Failed to cleanup browser for task {task_id}: {e}")




class _StreamCall:
    """One streaming request, shared by its worker thread and the waiting one."""

    def __init__(self, agent, api_kwargs: dict, on_first_delta=None):
        self.agent = agent
        self.api_kwargs = api_kwargs
        # Portal mode counts what arrives, for calls that never finish.
        gate = getattr(agent, "tool_gate", None)
        self.counter: Any = gate.counter(agent) if gate is not None else None
        self.client = _RequestClient(agent)
        self.response: Any = None
        self.error: Optional[BaseException] = None
        # Tools whose call started arriving. If the stream dies before their
        # arguments are complete, the user is told these did not run.
        self.partial_tool_names: list = []
        # Counters and headers of the current attempt, for the retry log.
        self.diag: Optional[dict] = None
        # Whether any answer text reached the user in this attempt.
        self.text_sent = False
        # Wall-clock timestamp of the last real streaming chunk.  The waiting
        # thread uses this to detect stale connections that keep receiving
        # SSE keep-alive pings but no actual data.
        self.last_chunk_at = time.time()
        # Set when the waiting thread shut this attempt's connection down
        # because it went silent (Anthropic only, see _kill_stale_stream).
        self.cut_off = False
        self._on_first_delta = on_first_delta
        self._first_delta_fired = False

    def start_attempt(self) -> None:
        """Forget what the dead attempt delivered, so the next starts clean."""
        self.partial_tool_names = []
        self.text_sent = False
        self._first_delta_fired = False

    def first_delta(self) -> None:
        if not self._first_delta_fired and self._on_first_delta:
            self._first_delta_fired = True
            try:
                self._on_first_delta()
            except Exception:
                pass

    def text(self, text: str) -> None:
        self.first_delta()
        self.agent._fire_stream_delta(text)
        self.text_sent = True

    def reasoning(self, text: str) -> None:
        self.first_delta()
        self.agent._fire_reasoning_delta(text)

    def tool_started(self, name: str) -> None:
        self.first_delta()
        self.agent._fire_tool_gen_started(name)

    def chunk_arrived(self, chunk: Any) -> None:
        """Note that data is flowing, so the stale detector leaves the stream alone."""
        if self.counter is not None:
            self.counter.arrived(chunk)
        self.last_chunk_at = time.time()
        self.agent._touch_activity("receiving stream response")
        # Best-effort — failures are swallowed so the streaming hot path is
        # never interrupted by diagnostic accounting.
        diag: Any = self.diag
        try:
            diag["chunks"] = int(diag.get("chunks", 0)) + 1
            if diag.get("first_chunk_at") is None:
                diag["first_chunk_at"] = self.last_chunk_at
            # Approximate byte size from the chunk's repr — exact wire bytes
            # aren't exposed by the SDK, but len(repr(chunk)) is a stable
            # proxy for "how much content arrived" that survives stub
            # provider differences.
            diag["bytes"] = int(diag.get("bytes", 0)) + len(repr(chunk))
        except Exception:
            pass


def _stream_bedrock(call: _StreamCall) -> Any:
    """Bedrock Converse uses boto3's converse_stream() with real-time delta
    callbacks — same UX as Anthropic and chat_completions streaming."""
    agent, api_kwargs = call.agent, call.api_kwargs

    def _worker():
        try:
            from agent.bedrock_adapter import (
                _get_bedrock_runtime_client,
                invalidate_runtime_client,
                is_stale_connection_error,
                stream_converse_with_callbacks,
            )
            region = api_kwargs.pop("__bedrock_region__", "us-east-1")
            api_kwargs.pop("__bedrock_converse__", None)
            client = _get_bedrock_runtime_client(region)
            try:
                raw_response = client.converse_stream(**api_kwargs)
            except Exception as exc:
                # Evict the cached client on stale-connection failures
                # so the outer retry loop builds a fresh client/pool.
                if is_stale_connection_error(exc):
                    invalidate_runtime_client(region)
                raise
            if call.counter is not None:
                call.counter.opened()
            call.response = stream_converse_with_callbacks(
                raw_response,
                on_text_delta=call.text if agent._has_stream_consumers() else None,
                on_tool_start=call.tool_started,
                on_reasoning_delta=call.reasoning if agent.reasoning_callback or agent.stream_delta_callback else None,
                on_interrupt_check=lambda: agent._interrupt_requested,
                **({"on_event": call.counter.arrived} if call.counter is not None else {}),
            )
        except Exception as e:
            call.error = e

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    while t.is_alive():
        t.join(timeout=0.3)
        if agent._interrupt_requested:
            raise InterruptedError("Agent interrupted during Bedrock API call")
    if call.error is not None:
        raise call.error
    return call.response


def _stream_request_timeout(agent) -> Any:
    """The httpx timeouts for one streaming request."""
    import httpx
    # Per-provider / per-model request_timeout_seconds (from config.yaml)
    # wins over the JANUS_API_TIMEOUT env default if the user set it.
    configured = get_provider_request_timeout(agent.provider, agent.model)
    if configured is not None:
        # Cap connect/pool at 60s even when provider timeout is higher.
        # connect/pool cover TCP handshake, not model inference.
        connect = min(configured, 60.0)
        return httpx.Timeout(connect=connect, read=configured, write=configured, pool=connect)

    base = float(os.getenv("JANUS_API_TIMEOUT", 1800.0))
    read = float(os.getenv("JANUS_STREAM_READ_TIMEOUT", 120.0))
    # Local providers (Ollama, llama.cpp, vLLM) can take minutes for
    # prefill on large contexts before producing the first token.
    # Auto-increase the httpx read timeout unless the user explicitly
    # overrode JANUS_STREAM_READ_TIMEOUT.
    if read == 120.0 and agent.base_url and is_local_endpoint(agent.base_url):
        read = base
        logger.debug(
            "Local provider detected (%s) — stream read timeout raised to %.0fs",
            agent.base_url, read,
        )
    return httpx.Timeout(connect=30.0, read=read, write=base, pool=30.0)


class _StreamedToolCalls:
    """Tool calls put together from the pieces a chat stream delivers."""

    def __init__(self):
        self._calls: dict = {}
        self._announced: set = set()
        # Ollama-compatible endpoints reuse index 0 for every tool call
        # in a parallel batch, distinguishing them only by id.  Track
        # the last seen id per raw index so we can detect a new tool
        # call starting at the same index and redirect it to a fresh slot.
        self._last_id_at: dict = {}  # raw index -> last seen non-empty id
        self._slot_at: dict = {}     # raw index -> current slot in _calls

    def __bool__(self) -> bool:
        return bool(self._calls)

    def _slot(self, piece: Any) -> int:
        raw = piece.index if piece.index is not None else 0
        piece_id = piece.id or ""
        self._slot_at.setdefault(raw, raw)
        if piece_id and raw in self._last_id_at and piece_id != self._last_id_at[raw]:
            self._slot_at[raw] = max(self._calls, default=-1) + 1
        if piece_id:
            self._last_id_at[raw] = piece_id
        return self._slot_at[raw]

    def add(self, piece: Any) -> Optional[str]:
        """Add one piece. Returns the tool's name the first time it is known."""
        slot = self._slot(piece)
        entry = self._calls.setdefault(slot, {
            "id": piece.id or "",
            "type": "function",
            "function": {"name": "", "arguments": ""},
            "extra_content": None,
        })
        if piece.id:
            entry["id"] = piece.id
        if piece.function:
            if piece.function.name:
                # Use assignment, not +=.  Function names are
                # atomic identifiers delivered complete in the
                # first chunk (OpenAI spec).  Some providers
                # (MiniMax M2.7 via NVIDIA NIM) resend the full
                # name in every chunk; concatenation would
                # produce "read_fileread_file".  Assignment
                # (matching the OpenAI Node SDK / LiteLLM /
                # Vercel AI patterns) is immune to this.
                entry["function"]["name"] = piece.function.name
            if piece.function.arguments:
                entry["function"]["arguments"] += piece.function.arguments
        extra = getattr(piece, "extra_content", None)
        if extra is None and hasattr(piece, "model_extra"):
            extra = (piece.model_extra or {}).get("extra_content")
        if extra is not None:
            entry["extra_content"] = extra.model_dump() if hasattr(extra, "model_dump") else extra

        name = entry["function"]["name"]
        if not name or slot in self._announced:
            return None
        self._announced.add(slot)
        return name

    def build(self) -> tuple[Optional[list], bool]:
        """The finished calls, and whether any has arguments that were cut off."""
        if not self._calls:
            return None, False
        calls = []
        truncated = False
        for slot in sorted(self._calls):
            tc = self._calls[slot]
            arguments = tc["function"]["arguments"]
            if arguments and arguments.strip():
                try:
                    json.loads(arguments)
                except json.JSONDecodeError:
                    # Attempt repair before flagging as truncated.
                    # Models like GLM-5.1 via Ollama produce trailing
                    # commas, unclosed brackets, Python None, etc.
                    # Without repair, these hit the truncation handler
                    # and kill the session.  _repair_tool_call_arguments
                    # returns "{}" for unrepairable args, which is far
                    # better than a crashed session.
                    repaired = _repair_tool_call_arguments(arguments, tc["function"]["name"] or "?")
                    if repaired != "{}":
                        arguments = repaired
                    else:
                        truncated = True
            calls.append(SimpleNamespace(
                id=tc["id"],
                type=tc["type"],
                extra_content=tc.get("extra_content"),
                function=SimpleNamespace(name=tc["function"]["name"], arguments=arguments),
            ))
        return calls, truncated


def _open_chat_stream(call: _StreamCall) -> Any:
    agent = call.agent
    stream_kwargs = {
        **call.api_kwargs,
        "stream": True,
        "stream_options": {"include_usage": True},
        "timeout": _stream_request_timeout(agent),
    }
    client = call.client.set(agent._create_request_openai_client(
        reason="chat_completion_stream_request",
        api_kwargs=stream_kwargs,
    ))
    # Reset stale-stream timer so the detector measures from this
    # attempt's start, not a previous attempt's last chunk.
    call.last_chunk_at = time.time()
    agent._touch_activity("waiting for provider response (streaming)")
    call.diag = agent._stream_diag_init()
    stream = client.chat.completions.create(**stream_kwargs)
    if call.counter is not None:
        call.counter.opened()

    # The OpenAI SDK Stream object exposes the underlying httpx
    # response via .response before any chunks are consumed.
    response = getattr(stream, "response", None)
    agent._capture_rate_limits(response)
    # Snapshot diagnostic headers (cf-ray, x-openrouter-provider, etc.)
    # so they survive even when the stream dies before any chunk
    # arrives.  Best-effort; never raises.
    agent._stream_diag_capture_response(call.diag, response)
    # Log OpenRouter response cache status when present.
    agent._check_openrouter_cache_status(response)
    return stream


def _stream_chat_completions(call: _StreamCall) -> Any:
    """Stream a chat completions response, shaped like a non-streaming one."""
    agent = call.agent
    stream = _open_chat_stream(call)
    content_parts: list = []
    reasoning_parts: list = []
    tool_calls = _StreamedToolCalls()
    finish_reason = None
    model_name = None
    usage = None
    for chunk in stream:
        call.chunk_arrived(chunk)
        if agent._interrupt_requested:
            break

        model_name = getattr(chunk, "model", None) or model_name
        # Usage comes in the final chunk, often with empty choices
        usage = getattr(chunk, "usage", None) or usage
        if not chunk.choices:
            continue

        delta = chunk.choices[0].delta
        reasoning_text = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
        if reasoning_text:
            reasoning_parts.append(reasoning_text)
            call.reasoning(reasoning_text)

        if delta and delta.content:
            content_parts.append(delta.content)
            if not tool_calls:
                call.text(delta.content)
            # Tool calls suppress regular content streaming (avoids
            # displaying chatty "I'll use the tool..." text alongside
            # tool calls).  But reasoning tags embedded in suppressed
            # content should still reach the display — otherwise the
            # reasoning box only appears as a post-response fallback,
            # rendering it confusingly after the already-streamed
            # response.  Route suppressed content through the stream
            # delta callback so its tag extraction can fire the
            # reasoning display.  Non-reasoning text is harmlessly
            # suppressed by the CLI's _stream_delta when the stream
            # box is already closed (tool boundary flush).
            elif agent.stream_delta_callback:
                try:
                    agent.stream_delta_callback(delta.content)
                    agent._record_streamed_assistant_text(delta.content)
                except Exception:
                    pass

        for piece in (delta and delta.tool_calls) or ():
            name = tool_calls.add(piece)
            if name:
                call.tool_started(name)
                call.partial_tool_names.append(name)

        finish_reason = chunk.choices[0].finish_reason or finish_reason

    finished_calls, truncated = tool_calls.build()

    # Zero-chunk guard: stream yielded nothing usable — a provider/upstream
    # error or malformed SSE, not a legitimate empty completion. Raise so the
    # retry machinery handles it instead of fabricating a successful turn.
    if finish_reason is None and not content_parts and not reasoning_parts and not tool_calls:
        raise RuntimeError(
            "Provider returned an empty stream with no finish_reason "
            "(possible upstream error or malformed SSE response)."
        )

    message = SimpleNamespace(
        role="assistant",
        content="".join(content_parts) or None,
        tool_calls=finished_calls,
        reasoning_content="".join(reasoning_parts) or None,
    )
    return SimpleNamespace(
        id="stream-" + str(uuid.uuid4()),
        model=model_name,
        choices=[SimpleNamespace(
            index=0,
            message=message,
            finish_reason="length" if truncated else finish_reason or "stop",
        )],
        usage=usage,
    )


def _stream_anthropic(call: _StreamCall) -> Any:
    """Stream an Anthropic Messages API response.

    Fires delta callbacks for real-time token delivery, but returns
    the native Anthropic Message object from get_final_message() so
    the rest of the agent loop (validation, tool extraction, etc.)
    works unchanged.
    """
    agent = call.agent
    has_tool_use = False

    # Reset stale-stream timer for this attempt
    call.last_chunk_at = time.time()
    call.cut_off = False
    call.diag = agent._stream_diag_init()
    with agent._anthropic_client.messages.stream(**call.api_kwargs) as stream:
        if call.counter is not None:
            call.counter.opened()
        # The Anthropic SDK exposes the raw httpx response on
        # ``stream.response``.  Snapshot diagnostic headers
        # immediately so they survive a stream that dies before the
        # first event.
        try:
            agent._stream_diag_capture_response(call.diag, getattr(stream, "response", None))
        except Exception:
            pass
        for event in stream:
            call.chunk_arrived(event)
            if agent._interrupt_requested:
                break

            event_type = getattr(event, "type", None)
            if event_type == "content_block_start":
                block = getattr(event, "content_block", None)
                if block and getattr(block, "type", None) == "tool_use":
                    has_tool_use = True
                    tool_name = getattr(block, "name", None)
                    if tool_name:
                        call.tool_started(tool_name)

            elif event_type == "content_block_delta":
                delta = getattr(event, "delta", None)
                delta_type = getattr(delta, "type", None)
                if delta_type == "text_delta":
                    text = getattr(delta, "text", "")
                    if text and not has_tool_use:
                        call.text(text)
                elif delta_type == "thinking_delta":
                    thinking_text = getattr(delta, "thinking", "")
                    if thinking_text:
                        call.reasoning(thinking_text)

        message = stream.get_final_message()
        # A connection we shut down can look like a normal end of the stream.
        # Without a stop reason, what arrived is only part of the answer.
        if call.cut_off and message.stop_reason is None:
            raise ConnectionError("stream went silent and was cut off")
        return message


_SSE_CONNECTION_PHRASES = (
    "connection lost",
    "connection reset",
    "connection closed",
    "connection terminated",
    "network error",
    "network connection",
    "terminated",
    "peer closed",
    "broken pipe",
    "upstream connect error",
)


def _is_connection_drop(error: Exception) -> bool:
    """Whether the network failed, as opposed to the provider saying no."""
    import httpx
    if isinstance(error, (
        httpx.ReadTimeout, httpx.ConnectTimeout, httpx.PoolTimeout,
        httpx.ConnectError, httpx.RemoteProtocolError, ConnectionError,
    )):
        return True
    # SSE error events from proxies (e.g. OpenRouter sends
    # {"error":{"message":"Network connection lost."}}) are
    # raised as APIError by the OpenAI SDK.  These are
    # semantically identical to httpx connection drops —
    # the upstream stream died — and should be retried with
    # a fresh connection.  Distinguish from HTTP errors:
    # APIError from SSE has no status_code, while
    # APIStatusError (4xx/5xx) always has one.
    from openai import APIError
    if not isinstance(error, APIError) or getattr(error, "status_code", None):
        return False
    text = str(error).lower()
    return any(phrase in text for phrase in _SSE_CONNECTION_PHRASES)


def _reconnect(call: _StreamCall, error: Exception, attempt: int, max_attempts: int, *, mid_tool_call: bool) -> None:
    """Report the drop and throw away the dead connections before a retry."""
    agent = call.agent
    agent._emit_stream_drop(
        error=error,
        attempt=attempt + 1,
        max_attempts=max_attempts,
        mid_tool_call=mid_tool_call,
        diag=call.diag,
    )
    reason = "stream_mid_tool_retry" if mid_tool_call else "stream_retry"
    call.client.close(f"{reason}_cleanup")
    # Also rebuild the primary client to purge any dead connections from
    # the pool.
    try:
        agent._replace_primary_openai_client(reason=f"{reason}_pool_cleanup")
    except Exception:
        pass


def _retry_after_delivery(
    call: _StreamCall, error: Exception, attempt: int, max_attempts: int, *, transient: bool,
) -> bool:
    """The stream died AFTER some text was delivered. True to try again.

    Normally we don't retry (the user already saw text, retrying would
    duplicate it).  BUT: if a tool call was in-flight when the stream died,
    silently aborting discards the tool call entirely.  In that case we
    prefer to retry — the user sees a brief "reconnecting" marker +
    duplicated preamble text, which is strictly better than a failed action
    with a "retry manually" message.  Limit this to transient connection
    errors (Clawdbot-style narrow gate): no tool has executed yet within this
    API call, so silent retry is safe wrt side-effects.
    """
    agent = call.agent
    if not (call.partial_tool_names and transient and attempt < max_attempts):
        logger.warning("Streaming failed after partial delivery, not retrying: %s", error)
        return False
    # Fire a "reconnecting" marker so the user sees why the preamble is
    # about to be re-streamed.  Structured WARNING is emitted by
    # ``_emit_stream_drop``; no additional INFO line needed.
    try:
        agent._fire_stream_delta(
            "\n\n⚠ Connection dropped mid tool-call; "
            "reconnecting…\n\n"
        )
    except Exception:
        pass
    # Reset the streamed-text buffer so the retry's fresh preamble doesn't
    # get double-recorded in _current_streamed_assistant_text (which would
    # pollute the interim-visible-text comparison).
    try:
        agent._reset_stream_delivery_tracking()
    except Exception:
        pass
    call.start_attempt()
    _reconnect(call, error, attempt, max_attempts, mid_tool_call=True)
    return True


def _retry_stream(call: _StreamCall, error: Exception, attempt: int, max_attempts: int) -> bool:
    """Decide what a failed attempt means. True to try again with a new connection.

    On False the error goes to the main retry loop instead of falling back to
    non-streaming inline.  The main loop has richer recovery: credential
    rotation, provider fallback, backoff, and — for "stream not supported" —
    will switch to non-streaming on the next attempt via _disable_streaming.
    """
    agent = call.agent
    malformed = agent._is_provider_stream_parse_error(error)
    # A cut-off connection fails in many ways (read error, TLS EOF, no message
    # at all).  An HTTP status means a newer connection got a real answer.
    cut_off = call.cut_off and not getattr(error, "status_code", None)
    transient = _is_connection_drop(error) or malformed or cut_off
    if call.text_sent:
        return _retry_after_delivery(call, error, attempt, max_attempts, transient=transient)

    if transient and attempt < max_attempts:
        _reconnect(call, error, attempt, max_attempts, mid_tool_call=False)
        return True

    if transient:
        # Retries exhausted. Log the final failure with full diagnostic
        # detail (chain, headers, bytes/elapsed) via the same helper used for
        # mid-flight retries — subagent lines get the ``[subagent-N]``
        # log_prefix so the parent can attribute them.
        agent._log_stream_retry(
            kind="exhausted",
            error=error,
            attempt=max_attempts,
            max_attempts=max_attempts,
            mid_tool_call=False,
            diag=call.diag,
        )
        what = "Provider returned malformed streaming data" if malformed else "Connection to provider failed"
        agent._buffer_status(
            f"❌ {what} after {max_attempts} attempts. "
            "The provider may be experiencing issues — "
            "try again in a moment."
        )
        return False

    text = str(error).lower()
    if "stream" in text and "not supported" in text:
        agent._disable_streaming = True
        agent._safe_print(
            "\n⚠  Streaming is not supported for this "
            "model/provider. Switching to non-streaming.\n"
            "   To avoid this delay, set display.streaming: false "
            "in config.yaml\n"
        )
    logger.info("Streaming failed before delivery: %s", error)
    return False


def _run_stream(call: _StreamCall) -> None:
    """The worker thread: stream the answer, reconnecting when the connection drops."""
    agent = call.agent
    max_attempts = env_int("JANUS_STREAM_RETRIES", 2) + 1
    try:
        for attempt in range(1, max_attempts + 1):
            # Check for interrupt before each retry attempt.  Without
            # this, /stop closes the HTTP connection (waiting thread),
            # but the retry loop opens a FRESH connection — negating the
            # interrupt entirely.  On slow providers (ollama-cloud) each
            # retry can block for the full stream-read timeout (120s+),
            # causing multi-minute delays between /stop and response.
            if agent._interrupt_requested:
                # Through the normal result channel, so callers never miss
                # an interrupt noticed here before the waiting thread sees it.
                call.error = InterruptedError("Agent interrupted before stream retry")
                return
            if call.counter is not None and attempt > 1:
                call.counter.again()
            try:
                if agent.api_mode == "anthropic_messages":
                    agent._try_refresh_anthropic_client_credentials()
                    call.response = _stream_anthropic(call)
                else:
                    call.response = _stream_chat_completions(call)
                return
            except Exception as e:
                if not _retry_stream(call, e, attempt, max_attempts):
                    call.error = e
                    return
    except InterruptedError as e:
        call.error = e
    finally:
        call.client.close("stream_request_complete")


def _stream_stale_timeout(agent, api_kwargs: dict) -> float:
    """Seconds without a chunk after which a stream counts as dead."""
    # Provider-configured stale timeout takes priority over env default.
    configured = get_provider_stale_timeout(agent.provider, agent.model)
    base = configured if configured is not None else float(os.getenv("JANUS_STREAM_STALE_TIMEOUT", 180.0))
    # Local providers (Ollama, oMLX, llama-cpp) can take 300+ seconds
    # for prefill on large contexts.  Disable the stale detector unless
    # the user explicitly set JANUS_STREAM_STALE_TIMEOUT.
    if base == 180.0 and agent.base_url and is_local_endpoint(agent.base_url):
        logger.debug("Local provider detected (%s) — stale stream timeout disabled", agent.base_url)
        return float("inf")
    # Scale the stale timeout for large contexts: slow models (like Opus)
    # can legitimately think for minutes before producing the first token
    # when the context is large.  Without this, the stale detector kills
    # healthy connections during the model's thinking phase, producing
    # spurious RemoteProtocolError ("peer closed connection").
    tokens = estimate_request_context_tokens(api_kwargs)
    if tokens > 100_000:
        return max(base, 300.0)
    if tokens > 50_000:
        return max(base, 240.0)
    return base


def _kill_stale_stream(call: _StreamCall, elapsed: float, threshold: float) -> None:
    """Close a connection that is kept alive by SSE pings but delivers no chunks,
    so the worker's retry loop can start a fresh one."""
    agent = call.agent
    model = call.api_kwargs.get("model", "unknown")
    tokens = estimate_request_context_tokens(call.api_kwargs)
    logger.warning(
        "Stream stale for %.0fs (threshold %.0fs) — no chunks received. "
        "model=%s context=~%s tokens. Killing connection.",
        elapsed, threshold, model, f"{tokens:,}",
    )
    agent._buffer_status(
        f"⚠️ No response from provider for {int(elapsed)}s "
        f"(model: {model}, "
        f"context: ~{tokens:,} tokens). "
        f"Reconnecting..."
    )
    if agent.api_mode == "anthropic_messages":
        # These requests run on the shared Anthropic client, not on
        # ``call.client``.  Only shut its sockets down: the worker owns the
        # connection and closes it (#29507), then opens a new one.
        call.cut_off = True
        agent._abort_request_openai_client(agent._anthropic_client, reason="stale_stream_kill")
    else:
        try:
            call.client.close("stale_stream_kill")
        except Exception:
            pass
        # Rebuild the primary client too — its connection pool
        # may hold dead sockets from the same provider outage.
        try:
            agent._replace_primary_openai_client(reason="stale_stream_pool_cleanup")
        except Exception:
            pass
    # Reset the timer so we don't kill repeatedly while
    # the worker thread processes the closure.
    call.last_chunk_at = time.time()
    agent._touch_activity(f"stale stream detected after {int(elapsed)}s, reconnecting")


_STREAM_HEARTBEAT_INTERVAL = 30.0  # seconds between gateway activity touches


def _wait_for_stream(call: _StreamCall, worker: threading.Thread, stale_timeout: float) -> None:
    """Wait for the worker, watching for a dead stream and for /stop."""
    agent = call.agent
    last_heartbeat = time.time()
    while worker.is_alive():
        worker.join(timeout=0.3)

        # Periodic heartbeat: touch the agent's activity tracker so the
        # gateway's inactivity monitor knows we're alive while waiting
        # for stream chunks.  Without this, long thinking pauses (e.g.
        # reasoning models) or slow prefill on local providers (Ollama)
        # trigger false inactivity timeouts.  The worker touches
        # activity on each chunk, but the gap between API call start
        # and first chunk can exceed the gateway timeout — especially
        # when the stale-stream timeout is disabled (local providers).
        now = time.time()
        if now - last_heartbeat >= _STREAM_HEARTBEAT_INTERVAL:
            last_heartbeat = now
            agent._touch_activity(
                f"waiting for stream response ({int(now - call.last_chunk_at)}s, no chunks yet)"
            )

        elapsed = time.time() - call.last_chunk_at
        if elapsed > stale_timeout:
            _kill_stale_stream(call, elapsed, stale_timeout)

        if agent._interrupt_requested:
            try:
                if agent.api_mode == "anthropic_messages":
                    agent._anthropic_client.close()
                    agent._rebuild_anthropic_client()
                else:
                    call.client.close("stream_interrupt_abort")
            except Exception:
                pass
            raise InterruptedError("Agent interrupted during streaming API call")


def _partial_stream_response(call: _StreamCall) -> Any:
    """What arrived before the stream died, as a response cut off by length.

    Text already reached the user, so raising would make the outer retry loop
    send it again.  finish_reason="length" makes the conversation loop's
    continuation machinery fire instead, and tool_calls=None prevents
    auto-execution of incomplete calls.
    """
    agent = call.agent
    text = (getattr(agent, "_current_streamed_assistant_text", "") or "").strip() or None
    names = list(call.partial_tool_names)
    if names:
        # Tell the user and the model which tool calls were dropped.
        name_str = ", ".join(names[:3])
        if len(names) > 3:
            name_str += f", +{len(names) - 3} more"
        warning = (
            f"\n\n⚠ Stream stalled mid tool-call "
            f"({name_str}); the action was not executed. "
            f"Ask me to retry if you want to continue."
        )
        text = (text or "") + warning
        # Fire as streaming delta so the user sees it immediately.
        try:
            agent._fire_stream_delta(warning)
        except Exception:
            pass
        logger.warning(
            "Partial stream dropped tool call(s) %s after %s chars "
            "of text; surfaced warning to user: %s",
            names, len(text), call.error,
        )
    else:
        logger.warning(
            "Partial stream delivered before error; returning "
            "length-truncated stub with %s chars of recovered "
            "content so the loop can continue from where the "
            "stream died: %s",
            len(text or ""), call.error,
        )
    message = SimpleNamespace(
        role="assistant", content=text, tool_calls=None, reasoning_content=None,
    )
    return SimpleNamespace(
        id=PARTIAL_STREAM_STUB_ID,
        model=getattr(agent, "model", "unknown"),
        choices=[SimpleNamespace(index=0, message=message, finish_reason=FINISH_REASON_LENGTH)],
        usage=None,
        _dropped_tool_names=names or None,
    )


def interruptible_streaming_api_call(agent, api_kwargs: dict, *, on_first_delta=None):
    """Streaming variant of _interruptible_api_call for real-time token delivery.

    Handles all three api_modes:
    - chat_completions: stream=True on OpenAI-compatible endpoints
    - anthropic_messages: client.messages.stream() via Anthropic SDK
    - codex_responses: delegates to _run_codex_stream (already streaming)

    Fires stream_delta_callback and _stream_callback for each text token.
    Tool-call turns suppress the callback — only text-only final responses
    stream to the consumer.  Returns a SimpleNamespace that mimics the
    non-streaming response shape so the rest of the agent loop is unchanged.

    Falls back to _interruptible_api_call on provider errors indicating
    streaming is not supported.
    """
    if agent._interrupt_requested:
        raise InterruptedError("Agent interrupted before streaming API call")

    if agent.api_mode == "codex_responses":
        # Codex streams internally via _run_codex_stream. The main dispatch
        # in _interruptible_api_call already calls it; we just need to
        # ensure on_first_delta reaches it. Store it on the instance
        # temporarily so _run_codex_stream can pick it up.
        agent._codex_on_first_delta = on_first_delta
        try:
            return agent._interruptible_api_call(api_kwargs)
        finally:
            agent._codex_on_first_delta = None

    call = _StreamCall(agent, api_kwargs, on_first_delta)
    if agent.api_mode == "bedrock_converse":
        return _stream_bedrock(call)

    stale_timeout = _stream_stale_timeout(agent, api_kwargs)
    worker = threading.Thread(target=_run_stream, args=(call,), daemon=True)
    worker.start()
    _wait_for_stream(call, worker, stale_timeout)
    if call.error is None:
        return call.response
    if call.text_sent:
        return _partial_stream_response(call)
    raise call.error


# ── Provider fallback ──────────────────────────────────────────────────



__all__ = [
    "interruptible_api_call",
    "build_api_kwargs",
    "build_assistant_message",
    "try_activate_fallback",
    "handle_max_iterations",
    "cleanup_task_resources",
    "interruptible_streaming_api_call",
]
