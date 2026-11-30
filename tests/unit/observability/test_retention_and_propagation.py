from __future__ import annotations

import datetime as dt

from opentelemetry.sdk.trace import TracerProvider

from usep.observability import propagation
from usep.observability.retention import RetentionClass, is_expired

NOW = dt.datetime(2026, 11, 29, tzinfo=dt.UTC)


def test_audit_is_never_expired_by_the_retention_job() -> None:
    assert not is_expired(RetentionClass.AUDIT, NOW - dt.timedelta(days=10_000), NOW)


def test_quarantined_records_expire_at_thirty_days() -> None:
    assert not is_expired(RetentionClass.QUARANTINE, NOW - dt.timedelta(days=29), NOW)
    assert is_expired(RetentionClass.QUARANTINE, NOW - dt.timedelta(days=30), NOW)


def test_logs_expire_at_ninety_days() -> None:
    assert is_expired(RetentionClass.LOGS, NOW - dt.timedelta(days=91), NOW)


def test_the_trace_context_survives_a_carrier_round_trip() -> None:
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("producer") as span:
        carrier = propagation.inject({})
    assert carrier["traceparent"].split("-")[1] == format(span.get_span_context().trace_id, "032x")

    context = propagation.extract(carrier)
    with tracer.start_as_current_span("consumer", context=context) as child:
        assert child.get_span_context().trace_id == span.get_span_context().trace_id
