"""Generic HTTP response and exception classification, with no vendor import.

See the target layout, section 4.

The actual `httpx.AsyncClient` call happens in a connector's own adapter (connector phase, out of
scope here); this module only turns a plain status code, header mapping, or a raised exception into
the vendor-neutral vocabulary `usep.ingestion.runtime.retry` understands.
"""

from __future__ import annotations

import errno
import socket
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
_RETRY_AFTER_STATUSES = frozenset(
    {HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.SERVICE_UNAVAILABLE, HTTPStatus.FORBIDDEN}
)
_RETRYABLE_CLIENT_STATUSES = frozenset(
    {HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_EARLY}
)
_SERVER_ERROR_STATUSES = range(HTTPStatus.INTERNAL_SERVER_ERROR, HTTPStatus.INTERNAL_SERVER_ERROR + 100)


class Classification(StrEnum):
    """How an HTTP response should be handled."""

    OK = "OK"
    RETRYABLE = "RETRYABLE"
    REJECTED = "REJECTED"


_AUTH_STATUSES = frozenset({401})
_REDIRECT_STATUSES = frozenset(range(300, 400)) - {304}  # 304 (not modified) is OK, handled above


def classify_status(status: int) -> Classification:
    """Classify a status code: retryable, refused for this object, or OK.

    2xx and 304 (unchanged) are OK. A login or maintenance redirect (3xx), a 401 (an expired token) and a 403 (a
    permission loss, which is often scope-wide) are RETRYABLE: a permanent one stalls the scope loudly, and an operator
    fixes it. 408, 425, 429 and 5xx are RETRYABLE too. Any other 4xx is REJECTED: a refusal of that one object, such as
    a missing issue (a 404) or a bad request (a 400).
    """
    if status in _SUCCESS_STATUSES:
        return Classification.OK
    if status in _AUTH_STATUSES or status in _REDIRECT_STATUSES or status == HTTPStatus.FORBIDDEN:
        return Classification.RETRYABLE
    if status in _RETRYABLE_CLIENT_STATUSES or status in _SERVER_ERROR_STATUSES:
        return Classification.RETRYABLE
    return Classification.REJECTED


def classify_response(status: int, headers: Mapping[str, str], *, now: datetime) -> Classification:
    """Classify a response: the entry point connectors use. The status decides; `Retry-After` is read by the retry loop."""
    del headers, now  # the status alone decides; `Retry-After` pauses the key in the retry loop, not here
    return classify_status(status)


def extract_retry_after_seconds(status: int, headers: Mapping[str, str], *, now: datetime) -> float | None:
    """Return the seconds a 429, 503 or 403 response's `Retry-After` header asks to wait.

    Returns `None` for any other status, or if the header is absent or unparseable. A 403 is included because a
    secondary rate limit can arrive as one.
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
        "ClientConnectorError",
        "ClientOSError",
        "SSLEOFError",
        "ConnectTimeout",
        "ReadTimeout",
        "NetworkError",
        "ConnectError",
        "RemoteProtocolError",
        "ServerDisconnectedError",
        "ServerTimeoutError",
    }
)


_TRANSIENT_OS_ERRNOS = frozenset({errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN})


def is_transient_exception(exc: BaseException) -> bool:
    """Return whether an exception is a timeout or connection-level failure.

    A timeout or connection failure is recognised by stdlib type or generically by the name of its
    class or any base class, so this module never imports the vendor client whose exception it is
    classifying.
    """
    if isinstance(exc, (TimeoutError, ConnectionError, socket.gaierror)):
        return True
    # A network that is down or unreachable is transient. Permission, missing-file and certificate errors are not.
    if isinstance(exc, OSError) and exc.errno in _TRANSIENT_OS_ERRNOS:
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
