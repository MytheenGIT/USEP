"""Token-bucket rate limiting, keyed (tenant, source_system, account, lane) (section 5.7).

The live and backfill lanes for the same (tenant, source_system, account) are always
two independent bucket instances — the backfill lane's rate is a configured fraction
of the live lane's, but the two buckets never share tokens, so a saturated backfill
lane can never starve the live lane (LLD §4.3).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from usep.core.clock import Clock
from usep.ingestion.domain.cursor import Lane

DEFAULT_RATE_PER_SECOND = 1.0


@dataclass(frozen=True, slots=True)
class RateLimitKey:
    """Identifies one rate-limit budget: tenant, source system, account and lane."""

    tenant_id: UUID
    source_system: str
    account: str
    lane: Lane


@dataclass(slots=True)
class _Bucket:
    rate_per_second: float
    capacity: float
    tokens: float
    updated_at: datetime  # when `tokens` is valid; later than now during a penalty, so nothing refills
    penalized_until: datetime | None = None  # the end of the longest penalty, kept for inspection
    shifted: float = 0.0  # seconds all reserved slots have been pushed back by penalties so far

    def _refill(self, now: datetime) -> None:
        if now <= self.updated_at:
            return
        elapsed = (now - self.updated_at).total_seconds()
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate_per_second)
        self.updated_at = now

    def wait_seconds(self, now: datetime) -> float:
        """Return how long a caller must wait: until any penalty ends, then until a token is free.

        The two waits add up, so callers queued behind a penalty wake one token interval apart
        instead of all at the moment the penalty ends.
        """
        self._refill(now)
        token_wait = max(1 - self.tokens, 0.0) / self.rate_per_second
        return self.pause_remaining(now) + token_wait

    def pause_remaining(self, now: datetime) -> float:
        """Return how long a penalty still has to run."""
        return max((self.updated_at - now).total_seconds(), 0.0)

    def pause_until(self, until: datetime, now: datetime) -> None:
        """Stop refilling until `until`; a shorter pause never cuts a longer one short."""
        self._refill(now)
        self.penalized_until = until if self.penalized_until is None else max(until, self.penalized_until)
        before = self.updated_at
        self.updated_at = max(self.updated_at, self.penalized_until)
        # Every slot already reserved sits after `before` on the timeline, so each moves by this much.
        self.shifted += (self.updated_at - before).total_seconds()

    def reserve(self, now: datetime) -> float:
        """Take one token now and return how long the caller must wait before using it.

        The token count may go negative: each concurrent caller reserves its own slot, so
        N callers are spread over N token intervals instead of all waking at once.
        """
        wait = self.wait_seconds(now)
        self.tokens -= 1
        return wait


class RateLimiter:
    """Owns one `_Bucket` per `RateLimitKey`."""

    def __init__(self, clock: Clock, *, backfill_fraction: float) -> None:
        """Build the limiter.

        Args:
            clock: Time source.
            backfill_fraction: The backfill lane's rate as a fraction of the live lane's.

        Raises:
            ValueError: If `backfill_fraction` is not above 0 and at most 1.
        """
        if not 0 < backfill_fraction <= 1:
            raise ValueError("backfill_fraction must be above 0 and at most 1")
        self._clock = clock
        self._backfill_fraction = backfill_fraction
        self._buckets: dict[RateLimitKey, _Bucket] = {}

    def configure(
        self,
        tenant_id: UUID,
        source_system: str,
        account: str,
        *,
        rate_per_second: float,
        capacity: float | None = None,
    ) -> None:
        """Set the live lane's rate; the backfill lane's rate is derived from it.

        The backfill lane's rate is `rate_per_second * backfill_fraction` (default fraction 0.5).

        Raises:
            ValueError: If `rate_per_second` is not positive (a zero rate would block forever).
        """
        if rate_per_second <= 0:
            raise ValueError("rate_per_second must be positive")
        live_capacity = capacity if capacity is not None else max(rate_per_second, 1.0)
        backfill_rate = rate_per_second * self._backfill_fraction
        lanes = (
            (Lane.LIVE, rate_per_second, live_capacity),
            (Lane.BACKFILL, backfill_rate, max(backfill_rate, 1.0)),
        )
        for lane, rate, lane_capacity in lanes:
            self._set_lane(RateLimitKey(tenant_id, source_system, account, lane), rate, lane_capacity)

    def _set_lane(self, key: RateLimitKey, rate: float, capacity: float) -> None:
        """Create a lane's bucket, or change the rate of an existing one without resetting it.

        A repeat call, for example on a configuration reload, must not wipe an active penalty or
        the debt of callers already waiting.
        """
        bucket = self._buckets.get(key)
        if bucket is None:
            self._buckets[key] = _Bucket(rate, capacity, capacity, self._clock.now())
            return
        bucket._refill(self._clock.now())  # time before this change is credited at the old rate
        bucket.rate_per_second = rate
        bucket.capacity = capacity
        bucket.tokens = min(bucket.tokens, capacity)

    def _bucket(self, key: RateLimitKey) -> _Bucket:
        if key not in self._buckets:
            # Conservative default for an unconfigured key, so a caller that forgets to call
            # configure() still gets rate-limited rather than unlimited.
            self.configure(
                key.tenant_id, key.source_system, key.account, rate_per_second=DEFAULT_RATE_PER_SECOND
            )
        return self._buckets[key]

    def wait_seconds(self, key: RateLimitKey) -> float:
        """Return how long a caller must wait for a token and any penalty, without reserving one.

        It does advance the refill clock, so it is an estimate of the next reservation, not a pure query.
        """
        return self._bucket(key).wait_seconds(self._clock.now())

    async def acquire(self, key: RateLimitKey) -> float:
        """Reserve a token, then wait for it and for any active penalty to expire.

        Returns the number of seconds slept (0 if none).

        The reservation happens before the first `await`, so concurrent callers on one key
        cannot all see the same free token.
        """
        bucket = self._bucket(key)
        shifted_at_reserve = bucket.shifted
        waited = bucket.reserve(self._clock.now())
        reserved_count = bucket.tokens  # the bucket's count just after this reservation
        try:
            if waited > 0:
                await asyncio.sleep(waited)
            # A 429 may have penalized the key while this caller slept. A penalty pushes every reserved
            # slot back by the same amount, so waiting out that amount keeps callers one token interval
            # apart instead of releasing them together when the penalty ends.
            while (extra := bucket.shifted - shifted_at_reserve) > 0:
                shifted_at_reserve += extra
                await asyncio.sleep(extra)
                waited += extra
        except BaseException:
            # Refund only the newest reservation. A refund under a later reservation would release two callers at one
            # instant, so a cancelled waiter with callers queued behind it keeps its interval.
            if bucket.tokens == reserved_count:
                bucket.tokens += 1
            raise
        return waited

    def penalize(self, key: RateLimitKey, duration_seconds: float) -> None:
        """Pause every caller on this key for `duration_seconds`.

        Section 5.7: a penalty pauses every caller on a key after a 429.
        """
        now = self._clock.now()
        self._bucket(key).pause_until(now + timedelta(seconds=duration_seconds), now)
