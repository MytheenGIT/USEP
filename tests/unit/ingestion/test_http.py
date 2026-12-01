from __future__ import annotations

import datetime as dt
import errno
import socket
import ssl
from datetime import UTC, datetime

import pytest

from usep.ingestion.runtime.http import (
    Classification,
    classify_response,
    classify_status,
    extract_retry_after_seconds,
    inject_tenant_trace_headers,
    is_transient_exception,
)


def test_classify_status() -> None:
    assert classify_status(200) is Classification.OK
    assert classify_status(304) is Classification.OK
    assert classify_status(429) is Classification.RETRYABLE
    assert classify_status(500) is Classification.RETRYABLE
    assert classify_status(503) is Classification.RETRYABLE
    assert classify_status(404) is Classification.REJECTED
    assert classify_status(403) is Classification.RETRYABLE  # a scope-wide permission loss hits every object
    assert classify_status(401) is Classification.RETRYABLE  # an expired token hits every object


def test_extract_retry_after_seconds_only_for_429() -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    assert extract_retry_after_seconds(500, {"Retry-After": "10"}, now=now) is None
    assert extract_retry_after_seconds(429, {}, now=now) is None
    assert extract_retry_after_seconds(429, {"Retry-After": "10"}, now=now) == 10.0


def test_is_transient_exception() -> None:
    assert is_transient_exception(TimeoutError())
    assert is_transient_exception(ConnectionError())

    class ReadTimeout(Exception):  # noqa: N818 - mirrors the httpx name the classifier matches
        pass

    assert is_transient_exception(ReadTimeout())
    assert not is_transient_exception(ValueError("not transient"))


def test_inject_tenant_trace_headers_does_not_mutate_input() -> None:
    original = {"Accept": "application/json"}
    merged = inject_tenant_trace_headers(original, tenant_id="t-1", trace_id="tr-1")
    assert original == {"Accept": "application/json"}
    assert merged["X-Tenant-Id"] == "t-1"
    assert merged["X-Trace-Id"] == "tr-1"
    assert merged["Accept"] == "application/json"


@pytest.mark.parametrize("failure", [PermissionError(), FileNotFoundError(), ssl.SSLCertVerificationError()])
def test_permanent_os_errors_are_not_transient(failure: OSError) -> None:
    assert not is_transient_exception(failure)


@pytest.mark.parametrize("name", ["RETRY-AFTER", "retry-after", "Retry-After", "rEtRy-AfTeR"])
def test_retry_after_header_is_found_whatever_its_case(name: str) -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    assert extract_retry_after_seconds(429, {name: "120"}, now=now) == 120.0


@pytest.mark.parametrize("status", [408, 425, 429, 500, 503])
def test_transient_statuses_are_retryable(status: int) -> None:
    assert classify_status(status) is Classification.RETRYABLE


def test_not_modified_is_ok_but_unfollowed_redirects_are_retryable() -> None:
    assert classify_status(304) is Classification.OK
    assert classify_status(301) is Classification.RETRYABLE
    assert classify_status(302) is Classification.RETRYABLE


def _named(name: str, *bases: type[BaseException]) -> BaseException:
    return type(name, bases or (Exception,), {})()


@pytest.mark.parametrize(
    "name", ["ReadError", "WriteError", "WriteTimeout", "PoolTimeout", "ServerDisconnectedError"]
)
def test_common_client_network_and_timeout_errors_are_transient(name: str) -> None:
    base = {
        "ReadError": "NetworkError",
        "WriteError": "NetworkError",
        "WriteTimeout": "TimeoutException",
        "PoolTimeout": "TimeoutException",
    }.get(name)
    exc = _named(name, type(base, (Exception,), {})) if base else _named(name)

    assert is_transient_exception(exc)


def test_an_unrelated_exception_with_a_similar_name_is_not_transient() -> None:
    assert not is_transient_exception(_named("ReadErrorHandlerMissing"))


def test_retry_after_is_read_on_a_503_as_well() -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    assert extract_retry_after_seconds(503, {"Retry-After": "3600"}, now=now) == 3600.0
    assert extract_retry_after_seconds(500, {"Retry-After": "3600"}, now=now) is None


def test_injected_tenant_and_trace_headers_replace_the_same_headers_in_any_case() -> None:
    merged = inject_tenant_trace_headers(
        {"x-tenant-id": "someone-else", "X-TRACE-ID": "stale", "Accept": "application/json"},
        tenant_id="t-1",
        trace_id="tr-1",
    )

    assert merged == {"Accept": "application/json", "X-Tenant-Id": "t-1", "X-Trace-Id": "tr-1"}


@pytest.mark.parametrize(
    "failure",
    [socket.gaierror(-2, "Name or service not known"), OSError(errno.ENETUNREACH, "Network is unreachable")],
)
def test_dns_failures_and_unreachable_networks_are_transient(failure: OSError) -> None:
    assert is_transient_exception(failure) is True


NOW = __import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").UTC)


def test_a_403_is_retryable_whether_or_not_it_carries_retry_after() -> None:
    assert classify_status(403) is Classification.RETRYABLE  # a scope-wide permission loss hits every object
    assert classify_response(403, {"Retry-After": "60"}, now=NOW) is Classification.RETRYABLE


def test_classify_response_reads_retry_after_so_a_rate_limited_403_is_retried() -> None:

    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert classify_response(403, {"Retry-After": "60"}, now=now) is Classification.RETRYABLE
    assert classify_response(403, {}, now=now) is Classification.RETRYABLE
