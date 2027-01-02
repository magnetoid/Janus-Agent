"""Input written to the prompt cache was processed anew, so the token cap counts it."""
from types import SimpleNamespace

from agent import cost_ledger


def test_cache_writes_count_and_cache_reads_do_not():
    cost_ledger.record_turn("s", "m", input_tokens=5, output_tokens=7, cache_write_tokens=1000,
                            cache_read_tokens=90_000, status="included", ts=cost_ledger._now_iso())
    assert cost_ledger.rolling_tokens() == 1012
    assert cost_ledger.spend_cap_exceeded({"budget": {"daily_tokens": 1000}})


def test_an_auxiliary_call_keeps_its_cache_writes():
    usage = SimpleNamespace(
        prompt_tokens=1105, completion_tokens=7,
        prompt_tokens_details=SimpleNamespace(cached_tokens=100, cache_write_tokens=1000))
    cost_ledger.record_auxiliary_call(SimpleNamespace(usage=usage, model="m"), "t", provider="openrouter")
    assert cost_ledger.rolling_tokens() == 1012
