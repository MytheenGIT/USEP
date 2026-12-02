"""Telemetry for short-lived workers such as Lambda (ADR-30, OI-95).

A Lambda environment can freeze as soon as the handler returns, so buffered spans and metrics
must be exported before that. `flush_on_return` wraps the handler and flushes in a `finally`, so
a failing handler still exports its telemetry.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Protocol

FLUSH_TIMEOUT_MS = 2000


class _Flushable(Protocol):
    def force_flush(self, timeout_millis: int = ...) -> bool: ...


def flush(*providers: _Flushable) -> None:
    """Export whatever the given tracer or meter providers still hold. Never raises."""
    for provider in providers:
        try:
            provider.force_flush(FLUSH_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 - telemetry must not fail the handler's result
            continue


def flush_on_return[**P, R](*providers: _Flushable) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorate a handler so that `providers` are flushed when it returns or raises."""

    def decorate(handler: Callable[P, R]) -> Callable[P, R]:
        @wraps(handler)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return handler(*args, **kwargs)
            finally:
                flush(*providers)

        return wrapper

    return decorate
