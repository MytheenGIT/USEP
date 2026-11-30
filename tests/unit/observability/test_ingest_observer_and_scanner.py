from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from usep.ingestion.sensitive.detector import detect
from usep.observability import context, ingest_observer
from usep.observability.ingest_observer import OtelIngestionObserver, status_class
from usep.observability.log import JsonFormatter
from usep.observability.metrics import Metrics

TENANT = uuid4()


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> InMemoryMetricReader:
    reader = InMemoryMetricReader()
    monkeypatch.setattr(
        ingest_observer, "_catalogue", Metrics(MeterProvider(metric_readers=[reader]).get_meter("t"))
    )
    return reader


def _points(reader: InMemoryMetricReader, name: str) -> list:
    data = reader.get_metrics_data()
    if data is None:
        return []
    return [
        p
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for m in sm.metrics
        if m.name == name
        for p in m.data.data_points
    ]


@pytest.mark.parametrize(("status", "expected"), [(200, "2xx"), (429, "4xx"), (503, "5xx"), (None, "error")])
def test_status_is_reduced_to_a_class(status: int | None, expected: str) -> None:
    assert status_class(status) == expected


def test_attempts_and_rate_waits_are_counted_with_the_bound_tenant(reader) -> None:
    observer = OtelIngestionObserver()
    with context.bind(tenant_id=str(TENANT)):
        observer.attempt(
            source_system="jira",
            endpoint="/issues/PROJ-1",
            status=429,
            latency_ms=120,
            retry_count=1,
            error_type=None,
        )
        observer.rate_wait(source_system="jira", lane="live", seconds=0.5)

    (attempt,) = _points(reader, "usep_source_attempts_total")
    assert dict(attempt.attributes) == {"tenant": str(TENANT), "source_family": "jira", "status_class": "4xx"}
    (wait,) = _points(reader, "usep_source_rate_wait_seconds")
    assert dict(wait.attributes)["lane"] == "live"


def test_the_endpoint_never_becomes_a_label(reader) -> None:
    OtelIngestionObserver().attempt(
        source_system="jira",
        endpoint="/issues/PROJ-SECRETISH-99",
        status=200,
        latency_ms=1,
        retry_count=0,
        error_type=None,
    )

    for point in _points(reader, "usep_source_attempts_total"):
        assert "PROJ-SECRETISH-99" not in str(dict(point.attributes))


def test_an_unusable_reason_is_dropped_and_the_retry_loop_is_not_broken(reader) -> None:
    OtelIngestionObserver().retry(
        source_system="jira", endpoint="/x", reason="not a token", delay_s=1
    )  # no raise

    assert _points(reader, "usep_source_retries_total") == []


def test_dead_letters_and_deferrals_are_counted(reader) -> None:
    observer = OtelIngestionObserver()
    observer.dead_letter(source_system="jira", endpoint="/x", reason="RETRYABLE")
    observer.deferred(source_system="jira", endpoint="/x", retry_at=datetime(2026, 12, 1, tzinfo=UTC))

    assert len(_points(reader, "usep_source_dead_letters_total")) == 1
    assert len(_points(reader, "usep_source_deferred_total")) == 1


def test_a_synthetic_run_leaves_no_restricted_pattern_in_its_telemetry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """OB-11 CI scanner: every output line of a run with planted secrets must be clean (synthetic values)."""
    planted = [
        "glpat-" + "e" * 20,  # SYNTHETIC
        "Bearer " + "f" * 24,  # SYNTHETIC
        "4111 1111 1111 1111",  # SYNTHETIC test card number
    ]
    formatter = JsonFormatter(service="usep-scan", version="0", component="C-01")
    logger = logging.getLogger("usep.scan")
    lines: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(formatter.format(record))  # type: ignore[method-assign]
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        with context.bind(tenant_id=str(TENANT)):
            for secret in planted:
                logger.warning(f"auth failed for {secret}")
                logger.info("object imported", extra={"object_id": secret, "counts": {"Q-PII": 1}})
            try:
                raise ValueError(f"leaked {planted[0]}")
            except ValueError:
                logger.exception("failed")
    finally:
        logger.removeHandler(handler)

    assert lines, "the run produced no log lines"
    for line in lines:
        for secret in planted:
            assert secret not in line
        assert not detect(line).matched, line
