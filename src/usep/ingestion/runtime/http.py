"""Generic HTTP response and exception classification, with no vendor import.

See the target layout, section 4.

The actual `httpx.AsyncClient` call happens in a connector's own adapter (connector phase, out of
scope here); this module only turns a plain status code, header mapping, or a raised exception into
the vendor-neutral vocabulary `usep.ingestion.runtime.retry` understands.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from http import HTTPStatus

from usep.ingestion.runtime.backoff import parse_retry_after

TENANT_HEADER = "X-Tenant-Id"
TRACE_HEADER = "X-Trace-Id"
RETRY_AFTER_HEADER = "Retry-After"
_SUCCESS_STATUSES = (
    *range(HTTPStatus.OK, HTTPStatus.MULTIPLE_CHOICES),
    HTTPStatus.NOT_MODIFIED,
)
_RETRY_AFTER_STATUSES = frozenset({HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.SERVICE_UNAVAILABLE})
_RETRYABLE_CLIENT_STATUSES = frozenset(
    {HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_EARLY}
)
_SERVER_ERROR_STATUSES = range(HTTPStatus.INTERNAL_SERVER_ERROR, HTTPStatus.INTERNAL_SERVER_ERROR + 100)


class Classification(StrEnum):
    """How an HTTP response should be handled."""

    OK = "OK"
    RETRYABLE = "RETRYABLE"
    REJECTED = "REJECTED"


def classify_status(status: int) -> Classification:
    """Classify a status code (section 5.7).

    2xx and 304 (unchanged) are OK. Any other 3xx is REJECTED: a redirect the caller did not follow
    is not data. 408, 425, 429 and 5xx are RETRYABLE. Any other 4xx is REJECTED.
    """
    if status in _SUCCESS_STATUSES:
        return Classification.OK
    if status in _RETRYABLE_CLIENT_STATUSES or status in _SERVER_ERROR_STATUSES:
        return Classification.RETRYABLE
    return Classification.REJECTED


def extract_retry_after_seconds(status: int, headers: Mapping[str, str], *, now: datetime) -> float | None:
    """Return the seconds a 429 or 503 response's `Retry-After` header asks to wait.

    Returns `None` for any other status, or if the header is absent or unparseable.
    """
    if status not in _RETRY_AFTER_STATUSES:
        return None
    wanted = RETRY_AFTER_HEADER.lower()
    value = next((v for name, v in headers.items() if name.lower() == wanted), None)
    if value is None:
        return None
    return parse_retry_after(value, now=now)


# Names of timeout and network failures in common HTTP clients (httpx, aiohttp). A subclass counts
# too, so `ReadError` and `WriteTimeout` are found through `NetworkError` and `TimeoutException`.
_TRANSIENT_EXCEPTION_TYPE_NAMES = frozenset(
    {
        "TimeoutError",
        "TimeoutException",
        "ConnectTimeout",
        "ReadTimeout",
        "NetworkError",
        "ConnectError",
        "RemoteProtocolError",
        "ServerDisconnectedError",
        "ServerTimeoutError",
    }
)


def is_transient_exception(exc: BaseException) -> bool:
    """Return whether an exception is a timeout or connection-level failure.

    A timeout or connection failure is recognised by stdlib type or generically by the name of its
    class or any base class, so this module never imports the vendor client whose exception it is
    classifying.
    """
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return any(cls.__name__ in _TRANSIENT_EXCEPTION_TYPE_NAMES for cls in type(exc).__mro__)


def inject_tenant_trace_headers(
    headers: Mapping[str, str], *, tenant_id: str, trace_id: str
) -> dict[str, str]:
    """A copy of `headers` with the tenant and trace propagation headers added."""
    ours = {TENANT_HEADER.lower(), TRACE_HEADER.lower()}
    merged = {name: value for name, value in headers.items() if name.lower() not in ours}
    merged[TENANT_HEADER] = tenant_id
    merged[TRACE_HEADER] = trace_id
    return merged
