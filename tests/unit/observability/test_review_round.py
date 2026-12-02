"""Regression tests for the code-review findings on this round."""

from __future__ import annotations

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry.sdk._logs import LoggerProvider

from usep.ingestion.audit_screen import check_details
from usep.observability import ingest_observer
from usep.observability.ingest_observer import OtelIngestionObserver, status_class
from usep.observability.telemetry import RedactingLoggingHandler


@pytest.mark.parametrize(
    ("status", "expected"),
    [("OK", "ok"), ("RETRYABLE", "retryable"), ("nonsense", "error"), (503, "5xx"), ("429", "4xx")],
)
def test_retry_classifications_and_odd_values_never_raise(status: Any, expected: str) -> None:
    assert status_class(status) == expected


def test_the_observer_survives_a_classification_name(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(ingest_observer, "_record", lambda name, value, **labels: calls.append(name))
    OtelIngestionObserver().attempt(
        source_system="jira", endpoint="/x", status="OK", latency_ms=5, retry_count=0, error_type=None
    )
    assert "usep_source_attempts_total" in calls


def test_a_non_finite_number_in_audit_details_is_refused() -> None:
    with pytest.raises(ValueError, match="finite"):
        check_details({"latency": float("nan")})
    with pytest.raises(ValueError, match="finite"):
        check_details({"latency": float("inf")})




def test_the_otlp_copy_leaves_the_original_record_untouched() -> None:
    handler = RedactingLoggingHandler(logger_provider=LoggerProvider())
    try:
        raise ValueError("token glpat-" + "x" * 20)  # SYNTHETIC
    except ValueError as exc:
        record = logging.LogRecord(
            "usep.t", logging.ERROR, __file__, 1, "failed", None, (type(exc), exc, exc.__traceback__)
        )
    handler.emit(record)
    assert record.exc_info is not None  # the stdout handler still sees the exception


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _raw_post(port: int, content_length: str) -> int:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("POST", "/page")
    conn.putheader("Authorization", "Bearer " + "t" * 40)
    conn.putheader("Content-Length", content_length)
    conn.endheaders()
    status = conn.getresponse().status
    conn.close()
    return status


def test_the_bridge_answers_a_bad_or_huge_length_with_a_status() -> None:
    from usep.observability.paging import ServiceNowClient, ServiceNowConfig, make_handler

    config = ServiceNowConfig("https://x.example", "u", "p")
    server = _serve(make_handler(config, ServiceNowClient(config), "t" * 40))
    try:
        assert _raw_post(server.server_address[1], "abc") == 400
        assert _raw_post(server.server_address[1], str(5 * 1024 * 1024)) == 413
    finally:
        server.shutdown()


def test_a_rollup_day_with_no_data_fails_when_data_is_expected(monkeypatch: pytest.MonkeyPatch) -> None:
    from usep.observability import rollup

    async def empty_run(*args: Any, **kwargs: Any) -> dict[str, int]:
        return {"stored": 0, "purged": 0}

    monkeypatch.setattr(rollup, "run", empty_run)
    monkeypatch.setenv("USEP_OBSERVABILITY_DSN", "postgresql://unused")
    assert rollup.main(["--day", "2026-11-20", "--expect-data"]) == 3
    assert rollup.main(["--day", "2026-11-20"]) == 0






def test_a_source_status_reaches_the_observer_as_its_class(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        ingest_observer,
        "_record",
        lambda name, value, **labels: (
            seen.append(labels["status_class"]) if name == "usep_source_attempts_total" else None
        ),
    )
    OtelIngestionObserver().attempt(
        source_system="jira", endpoint="/x", status="503", latency_ms=5, retry_count=0, error_type=None
    )
    OtelIngestionObserver().attempt(
        source_system="jira", endpoint="/x", status="200", latency_ms=5, retry_count=0, error_type=None
    )
    assert seen == ["5xx", "2xx"]


def test_the_retry_call_passes_the_http_status_when_the_sender_has_it() -> None:
    import asyncio
    from uuid import uuid4 as _uuid

    from tests.fakes.clock import FakeClock

    from usep.core.clock import Clock
    from usep.ingestion.runtime.observer import ListObserver
    from usep.ingestion.runtime.rate_limiter import RateLimiter, RateLimitKey
    from usep.ingestion.runtime.retry import Classification, RetryPolicy, SendOutcome, call_with_retry

    clock: Clock = FakeClock()
    limiter = RateLimiter(clock, backfill_fraction=0.5)
    key = RateLimitKey(_uuid(), "jira", "acct", "live")
    limiter.configure(key.tenant_id, "jira", "acct", rate_per_second=100.0)
    observer = ListObserver()

    async def send() -> SendOutcome[str]:
        return SendOutcome(Classification.OK, value="ok", http_status=200)

    asyncio.run(
        call_with_retry(
            send,
            key=key,
            policy=RetryPolicy(),
            rate_limiter=limiter,
            clock=clock,
            observer=observer,
            endpoint="/x",
            source_system="jira",
        )
    )
    attempts = [e for e in observer.events if type(e).__name__ == "AttemptEvent"]
    assert attempts and attempts[0].status == "200"


def test_a_payload_that_is_not_an_alertmanager_object_gets_a_400() -> None:
    from usep.observability.paging import _is_alertmanager_payload

    assert _is_alertmanager_payload({"alerts": [{"fingerprint": "x"}]})
    assert _is_alertmanager_payload({})
    assert not _is_alertmanager_payload([])
    assert not _is_alertmanager_payload({"alerts": None})
    assert not _is_alertmanager_payload({"alerts": ["not an object"]})






def test_the_otlp_copy_carries_the_bound_context_ids_and_leaves_the_original_alone() -> None:
    from usep.observability import context
    from usep.observability.telemetry import _otlp_copy

    record = logging.LogRecord("usep.t", logging.INFO, __file__, 1, "hello", None, None)
    tenant = str(uuid4())
    with context.bind(tenant_id=tenant):
        copy = _otlp_copy(record)
    assert copy.__dict__["tenant_id"] == tenant
    assert "tenant_id" not in record.__dict__


def test_a_content_hash_that_is_not_a_sha256_digest_is_still_refused() -> None:
    with pytest.raises(ValueError):
        check_details({"content_hash": "4111 1111 1111 1111 " + "x" * 40})


class _QueryLog:
    def __init__(self) -> None:
        self.queried: list[object] = []

    def open_incident_for(self, correlation_id: object) -> None:
        self.queried.append(correlation_id)
        return None

    def create(self, fields: object) -> str:
        return "sys_id"

    def resolve(self, sys_id: object, note: object) -> None:
        pass


def _alert(fingerprint: object) -> dict:
    return {"fingerprint": fingerprint, "status": "firing", "labels": {}, "annotations": {}}


def test_a_bad_fingerprint_is_refused_alone_and_never_queried() -> None:
    from usep.observability.paging import ServiceNowConfig, _handle_payload

    config = ServiceNowConfig("https://x.example", "u", "p")
    client = _QueryLog()
    actions = _handle_payload({"alerts": [_alert("x^ORa=b"), _alert("9f2c1a7e03b4d5e6")]}, client, config)
    assert actions == ["refused", "created"]  # the valid alert in the same webhook is still processed
    assert client.queried == ["9f2c1a7e03b4d5e6"]


def test_a_null_or_non_string_fingerprint_is_refused_not_turned_into_text() -> None:
    from usep.observability.paging import ServiceNowConfig, _handle_payload

    config = ServiceNowConfig("https://x.example", "u", "p")
    for bad in (None, 0, False, [], {}):
        client = _QueryLog()
        assert _handle_payload({"alerts": [_alert(bad)]}, client, config) == ["refused"], bad
        assert client.queried == [], bad
    assert _handle_payload({"alerts": [{"status": "firing"}]}, _QueryLog(), config) == ["skipped"]


def test_a_sealed_ingestion_record_keeps_its_content_digest_and_old_records_keep_their_hash() -> None:
    from datetime import UTC, datetime

    from usep.ingestion import audit_chain
    from usep.ingestion.ports.audit import AuditEvent

    at = datetime(2026, 12, 1, tzinfo=UTC)
    with_digest = AuditEvent(
        source="jira", action="object.imported", status="ok", at=at, details={"object_id": "P-1"},
        content_hash="a" * 64,
    )  # fmt: skip
    without = AuditEvent(source="jira", action="object.skipped_unchanged", status="ok", at=at, details={})
    sealed = audit_chain.seal(uuid4(), None, with_digest, "1.0", None)
    plain = audit_chain.seal(uuid4(), None, without, "1.0", None)

    assert sealed["details"]["content_hash"] == "a" * 64
    assert "content_hash" not in plain["details"]
    assert audit_chain.verify([sealed])


def test_the_production_seal_withholds_a_refused_object_id() -> None:
    from datetime import UTC, datetime

    from usep.ingestion import audit_chain
    from usep.ingestion.ports.audit import AuditEvent

    event = AuditEvent(
        source="jira",
        action="object.imported",
        status="ok",
        at=datetime(2026, 12, 1, tzinfo=UTC),
        details={"object_id": " ".join(f"word{i}" for i in range(12))},
    )  # more words than the rules allow
    sealed = audit_chain.seal(uuid4(), None, event, "1.0", None)
    assert sealed["details"]["object_id"] == "withheld"
    assert audit_chain.verify([sealed])


class _RecordingConnection:
    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple]] = []

    def transaction(self):
        class _Tx:
            async def __aenter__(self):
                return None

            async def __aexit__(self, *exc):
                return False

        return _Tx()

    async def execute(self, sql, params=()):
        self.statements.append((sql, tuple(params)))


async def test_a_partial_rollup_deletes_nothing_and_upserts_on_the_full_key() -> None:
    import datetime as dt

    from usep.observability.rollup import DailyRow, store

    day = dt.date(2026, 11, 30)
    connection = _RecordingConnection()
    await store(
        connection, [DailyRow(day=day, metric="usep_http_requests_total", labels={"tenant": "A"}, value=5.0)]
    )

    assert not [sql for sql, _ in connection.statements if sql.startswith("DELETE")]  # no series is erased
    ((sql, _),) = connection.statements
    assert "ON CONFLICT (day, metric, labels)" in sql




