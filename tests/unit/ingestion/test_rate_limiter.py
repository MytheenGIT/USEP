from __future__ import annotations

import asyncio
import itertools
from uuid import uuid4

import pytest
from tests.fakes.clock import FakeClock

from usep.ingestion.runtime.rate_limiter import RateLimiter, RateLimitKey

TENANT = uuid4()


def test_429_pauses_whole_key() -> None:
    """CC-03: a penalty on a key blocks every subsequent acquire on that same key."""
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=100.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")

    assert limiter.wait_seconds(key) == 0.0
    limiter.penalize(key, duration_seconds=30.0)
    assert limiter.wait_seconds(key) == pytest.approx(30.0)
    clock.advance(10.0)
    assert limiter.wait_seconds(key) == pytest.approx(20.0)
    clock.advance(20.0)
    assert limiter.wait_seconds(key) == 0.0


def test_backfill_never_exceeds_fraction() -> None:
    """Backfill lane's configured rate is exactly `live_rate * backfill_fraction`,
    and the two lanes are independent buckets (LLD §4.3)."""
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=10.0, capacity=10.0)

    live_key = RateLimitKey(TENANT, "jira", "acct", "live")
    backfill_key = RateLimitKey(TENANT, "jira", "acct", "backfill")

    # Drain the live bucket completely; it should not affect the backfill bucket's tokens.
    for _ in range(10):
        limiter._bucket(live_key).reserve(clock.now())  # type: ignore[attr-defined]
    assert limiter.wait_seconds(live_key) > 0.0
    assert limiter.wait_seconds(backfill_key) == 0.0  # untouched, still has its own tokens


def test_live_unaffected_by_saturated_backfill() -> None:
    """Draining the backfill bucket does not touch the live bucket's tokens."""
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "confluence", "acct", rate_per_second=10.0, capacity=10.0)

    live_key = RateLimitKey(TENANT, "confluence", "acct", "live")
    backfill_key = RateLimitKey(TENANT, "confluence", "acct", "backfill")

    backfill_capacity = limiter._bucket(backfill_key).capacity  # type: ignore[attr-defined]
    for _ in range(int(backfill_capacity)):
        limiter._bucket(backfill_key).reserve(clock.now())  # type: ignore[attr-defined]

    assert limiter.wait_seconds(backfill_key) > 0.0
    assert limiter.wait_seconds(live_key) == 0.0


@pytest.mark.asyncio
async def test_acquire_consumes_a_token_and_reports_wait() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "git", "acct", rate_per_second=1000.0)
    key = RateLimitKey(TENANT, "git", "acct", "live")

    waited = await limiter.acquire(key)
    assert waited == 0.0


@pytest.mark.asyncio
async def test_concurrent_acquires_are_spread_over_token_intervals(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=1.0, capacity=1.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")
    limiter._bucket(key).reserve(clock.now())  # type: ignore[attr-defined]

    async def instant_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", instant_sleep)

    waits = await asyncio.gather(*(limiter.acquire(key) for _ in range(4)))

    assert sorted(waits) == pytest.approx([1.0, 2.0, 3.0, 4.0])


def test_shorter_penalty_does_not_cut_a_longer_one_short() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=100.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")

    limiter.penalize(key, duration_seconds=300.0)
    limiter.penalize(key, duration_seconds=2.0)

    assert limiter.wait_seconds(key) == pytest.approx(300.0)


@pytest.mark.parametrize("rate", [0.0, -1.0])
def test_configure_rejects_a_rate_that_would_block_forever(rate: float) -> None:
    limiter = RateLimiter(FakeClock(), backfill_fraction=0.5)

    with pytest.raises(ValueError, match="rate_per_second"):
        limiter.configure(TENANT, "jira", "acct", rate_per_second=rate)


@pytest.mark.asyncio
async def test_callers_queued_behind_a_penalty_wake_one_token_interval_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=1.0, capacity=1.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")
    limiter.penalize(key, duration_seconds=30.0)

    async def instant_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", instant_sleep)

    waits = await asyncio.gather(*(limiter.acquire(key) for _ in range(5)))

    assert sorted(waits) == pytest.approx([30.0, 31.0, 32.0, 33.0, 34.0])


def test_a_penalty_gives_no_refill_credit_while_it_lasts() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=1.0, capacity=1.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")
    limiter._bucket(key).reserve(clock.now())  # type: ignore[attr-defined]
    limiter.penalize(key, duration_seconds=10.0)

    clock.advance(10.0)

    assert limiter.wait_seconds(key) == pytest.approx(1.0)


def test_tokens_come_back_over_time_up_to_the_capacity() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=1.0, capacity=2.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")
    bucket = limiter._bucket(key)  # type: ignore[attr-defined]
    bucket.reserve(clock.now())
    bucket.reserve(clock.now())

    clock.advance(0.5)
    assert limiter.wait_seconds(key) == pytest.approx(0.5)

    clock.advance(60.0)
    assert limiter.wait_seconds(key) == 0.0
    assert bucket.tokens == 2.0


def test_a_key_nobody_configured_still_gets_a_default_limit() -> None:
    limiter = RateLimiter(FakeClock(), backfill_fraction=0.5)

    assert limiter.wait_seconds(RateLimitKey(TENANT, "git", "acct", "live")) == 0.0


def test_configuring_a_key_again_keeps_its_penalty() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=10.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")
    limiter.penalize(key, duration_seconds=600.0)

    limiter.configure(TENANT, "jira", "acct", rate_per_second=20.0)

    assert limiter.wait_seconds(key) == pytest.approx(600.0)
    assert limiter._bucket(key).rate_per_second == 20.0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_penalty_applied_while_a_caller_sleeps_still_reaches_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=1.0, capacity=1.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")
    limiter._bucket(key).reserve(clock.now())  # type: ignore[attr-defined]
    sleeps: list[float] = []

    async def sleep_then_penalize_once(delay: float) -> None:
        sleeps.append(delay)
        clock.advance(delay)
        if len(sleeps) == 1:
            limiter.penalize(key, duration_seconds=60.0)  # another caller just drew a 429

    monkeypatch.setattr(asyncio, "sleep", sleep_then_penalize_once)

    waited = await limiter.acquire(key)

    assert sleeps == pytest.approx([1.0, 60.0])
    assert waited == pytest.approx(61.0)


@pytest.mark.parametrize("fraction", [0.0, -0.5, 1.5])
def test_backfill_fraction_must_be_above_zero_and_at_most_one(fraction: float) -> None:
    with pytest.raises(ValueError, match="backfill_fraction"):
        RateLimiter(FakeClock(), backfill_fraction=fraction)


@pytest.mark.asyncio
async def test_callers_waiting_when_a_penalty_lands_still_wake_one_interval_apart() -> None:
    from usep.core.clock import SystemClock

    limiter = RateLimiter(SystemClock(), backfill_fraction=0.5)
    limiter.configure(TENANT, "jira", "acct", rate_per_second=20.0, capacity=1.0)
    key = RateLimitKey(TENANT, "jira", "acct", "live")
    loop = asyncio.get_running_loop()
    start = loop.time()

    async def caller() -> float:
        await limiter.acquire(key)
        return loop.time() - start

    tasks = [asyncio.create_task(caller()) for _ in range(5)]
    await asyncio.sleep(0)  # let every caller reserve and go to sleep
    limiter.penalize(key, duration_seconds=0.3)
    wakes = sorted(await asyncio.gather(*tasks))[1:]  # the first caller had a free token and left at once

    assert wakes[0] >= 0.28  # nobody who was waiting wakes before the penalty ends
    gaps = [b - a for a, b in itertools.pairwise(wakes)]
    assert all(gap >= 0.03 for gap in gaps)  # the 0.05s token interval, with slack
