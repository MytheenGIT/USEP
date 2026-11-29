"""POST with a few retries for the failures that pass by themselves: a busy or failing service, a failed connection."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
TRIES = 3
MAX_WAIT_SECONDS = 30.0


def _wait(response: httpx.Response | None, attempt: int) -> float:
    """`Retry-After` (seconds) when the service gives it, otherwise 1, 2, 4 ... seconds. Never more than the cap."""
    header = response.headers.get("retry-after") if response is not None else None
    try:
        seconds = float(header) if header else float(2**attempt)
    except ValueError:  # an HTTP date: not worth parsing here
        seconds = float(2**attempt)
    return min(max(seconds, 0.0), MAX_WAIT_SECONDS)


def post_with_retry(
    client: httpx.Client,
    url: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    **kwargs: Any,
) -> httpx.Response:
    """The response of the first try that is not a retryable status. After the last try the last response is returned
    (the caller decides with `raise_for_status`) or, for a dropped connection, the error is raised.
    """
    for attempt in range(TRIES):
        last = attempt == TRIES - 1
        try:
            response = client.post(url, **kwargs)
        except (
            httpx.ConnectError,
            httpx.ConnectTimeout,
        ):  # never sent: safe to send again
            if last:
                raise
            sleep(_wait(None, attempt))
            continue
        if response.status_code not in RETRY_STATUS or last:
            return response
        sleep(_wait(response, attempt))
    raise AssertionError("unreachable")  # the last try always returns or raises
