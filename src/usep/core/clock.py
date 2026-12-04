"""Clock port. Time and sleeping go through here so tests run instantly and deterministically.

Timestamps are UTC ISO 8601 with milliseconds (LLD 1).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Protocol


def to_iso(epoch_seconds: float) -> str:
    dt = datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def from_iso(value: str) -> float:
    """Inverse of to_iso for UTC values ending in Z."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


class Clock(Protocol):
    def time(self) -> float: ...
    def now(self) -> datetime: ...
    def iso(self) -> str: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def time(self) -> float:
        return time.time()

    def now(self) -> datetime:
        """Current UTC time as an aware datetime (used by the ingestion runtime)."""
        return datetime.now(timezone.utc)

    def iso(self) -> str:
        return to_iso(time.time())

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class FakeClock:
    """Manual clock: sleep() advances time and records the delay."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self._now = start
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self._now

    def now(self) -> datetime:
        return datetime.fromtimestamp(self._now, tz=timezone.utc)

    def iso(self) -> str:
        return to_iso(self._now)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self._now += seconds

    def advance(self, seconds: float) -> None:
        self._now += seconds
