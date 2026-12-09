"""A short throttle benches a key for seconds; a used-up plan for an hour."""

import pytest

import agent.credential_pool as cp


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(cp.time, "time", lambda: now[0])
    return now


@pytest.fixture
def pool(monkeypatch, clock):
    monkeypatch.setattr(cp, "write_credential_pool", lambda *a, **k: None)
    monkeypatch.setattr(cp, "get_pool_strategy", lambda provider: cp.STRATEGY_FILL_FIRST)
    cp._throttle_strikes.clear()
    entry = cp.PooledCredential(
        provider="openrouter", id="a", label="a", auth_type="api_key", priority=0,
        source="manual", access_token="k",
    )
    return cp.CredentialPool("openrouter", [entry])


def _fail(pool, status=429, **context):
    """Fail the pool's key; return how long it is benched."""
    pool.mark_exhausted_and_rotate(
        status_code=status, error_context=context, api_key_hint="k"
    )
    return cp._exhausted_until(pool.entries()[0]) - cp.time.time()


def test_a_throttled_key_is_back_within_a_minute(pool, clock):
    assert _fail(pool, message="Too many requests") <= 60
    assert pool.select() is None
    clock[0] += 60
    assert pool.select() is not None


@pytest.mark.parametrize("context", [
    {"reason": "usage_limit_reached"},
    {"message": "You have hit your weekly limit"},
    {"message": "Rate limit reached for requests per day (RPD)"},
    {"reason": "insufficient_quota"},
])
def test_a_used_up_plan_is_not_a_short_throttle(pool, context):
    assert _fail(pool, **context) == cp.EXHAUSTED_TTL_429_SECONDS


@pytest.mark.parametrize("status", [402, 500])
def test_other_failures_keep_their_cooldown(pool, status):
    assert _fail(pool, status, message="nope") == cp.EXHAUSTED_TTL_DEFAULT_SECONDS


def test_the_providers_own_reset_time_wins(pool, clock):
    assert _fail(pool, message="slow down", reset_at=clock[0] + 7) == 7


def test_repeated_throttles_back_off_up_to_the_old_cooldown(pool, clock):
    """Otherwise two throttled keys would take turns for ever."""
    waits = []
    for _ in range(8):
        waits.append(_fail(pool, message="Too many requests"))
        clock[0] += waits[-1]
    assert all(b > a for a, b in zip(waits, waits[1:]) if b < cp.EXHAUSTED_TTL_429_SECONDS)
    assert waits[-1] == cp.EXHAUSTED_TTL_429_SECONDS


def test_backoff_holds_in_a_pool_loaded_afresh(pool, clock):
    """Each agent loads its own pool."""
    first = _fail(pool, message="Too many requests")
    clock[0] += first
    again = cp.CredentialPool("openrouter", pool.entries())
    assert _fail(again, message="Too many requests") > first


def test_a_quiet_spell_resets_the_backoff(pool, clock):
    first = _fail(pool, message="Too many requests")
    clock[0] += first + 2 * cp.EXHAUSTED_TTL_429_SECONDS
    assert _fail(pool, message="Too many requests") == first
