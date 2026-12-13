"""Regression guard for #31273: HTTP 402 (billing exhaustion) must abort
after credential-pool rotation and provider fallback have failed.

Before the fix, ``FailoverReason.billing`` was in the exclusion set that
prevents the loop's ``is_client_error`` branch from firing.  When a user
ran a pay-per-token provider (OpenRouter, etc.) with no credential pool
and no fallback configured, a single 402 cascaded into
``agent.api_max_retries`` paid requests against an exhausted balance.
Real-world impact: ~$40 burned in 48h on a 24/7 gateway routing Telegram
+ Discord traffic.

The fix removes ``FailoverReason.billing`` from the exclusion set.  By
the time control reaches the ``is_client_error`` check:
  * credential-pool rotation has already run (and either ``continue``d
    on rotation, or returned False because the pool is exhausted/absent).
  * the eager-fallback branch for billing has also run (and either
    ``continue``d on fallback activation, or fell through because no
    fallback is configured).
Falling through to the retry-backoff path from here just burns paid
requests with no recovery mechanism left.  Aborting mirrors how 401/403
(also ``should_fallback=True``) already behave once their recovery paths
have failed.
"""
from __future__ import annotations


from types import SimpleNamespace

from agent.conversation_loop import _is_client_error
from agent.error_classifier import FailoverReason


def _aborts(reason, *, retryable, should_compress=False, error=None):
    """Whether the loop stops instead of retrying."""
    classified = SimpleNamespace(reason=reason, retryable=retryable, should_compress=should_compress)
    return _is_client_error(error or RuntimeError("provider error"), classified,
                            reason == FailoverReason.context_overflow)


def test_billing_now_aborts_the_loop():
    """What classify_api_error() returns for a plain 402, once rotation and
    fallback have failed."""
    assert _aborts(FailoverReason.billing, retryable=False)


def test_rate_limit_still_retries():
    """Retry-After backoff and pool rotation are the right recovery here."""
    assert not _aborts(FailoverReason.rate_limit, retryable=True)
    assert not _aborts(FailoverReason.rate_limit, retryable=False)


def test_local_validation_error_still_aborts():
    assert _aborts(FailoverReason.unknown, retryable=True, error=ValueError("bad argument"))


def test_context_overflow_still_falls_through_to_compression():
    assert not _aborts(FailoverReason.context_overflow, retryable=True, should_compress=True)
