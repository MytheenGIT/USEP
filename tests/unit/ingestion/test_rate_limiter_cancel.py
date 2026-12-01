from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from tests.fakes.clock import FakeClock

from usep.ingestion.runtime.rate_limiter import RateLimiter, RateLimitKey


@pytest.mark.asyncio
async def test_a_cancelled_waiter_gives_its_token_back() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    key = RateLimitKey(uuid4(), "jira", "acct", "live")
    limiter.configure(key.tenant_id, "jira", "acct", rate_per_second=1.0)
    await limiter.acquire(key)  # uses the only token
    before = limiter._bucket(key).tokens

    waiter = asyncio.create_task(limiter.acquire(key))  # reserves a slot, then sleeps for it
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert limiter._bucket(key).tokens == pytest.approx(before)  # the reservation was returned


@pytest.mark.asyncio
async def test_a_cancelled_waiter_with_callers_queued_behind_it_keeps_its_interval() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    key = RateLimitKey(uuid4(), "jira", "acct", "live")
    limiter.configure(key.tenant_id, "jira", "acct", rate_per_second=1.0)
    await limiter.acquire(key)
    first = asyncio.create_task(limiter.acquire(key))
    await asyncio.sleep(0)
    second = asyncio.create_task(limiter.acquire(key))  # queued behind the first
    await asyncio.sleep(0)
    before = limiter._bucket(key).tokens

    assert before < 0  # the bucket was in debt while both waited
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert limiter._bucket(key).tokens == pytest.approx(before)  # the middle cancel refunded nothing
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
