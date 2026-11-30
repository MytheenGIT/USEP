from __future__ import annotations

from uuid import uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from usep.observability.metrics import SPEC, Metrics


@pytest.fixture
def reader_and_metrics() -> tuple[InMemoryMetricReader, Metrics]:
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader]).get_meter("test")
    return reader, Metrics(meter)


def _values(reader: InMemoryMetricReader, name: str) -> list:
    data = reader.get_metrics_data()
    return [
        point
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for metric in sm.metrics
        if metric.name == name
        for point in metric.data.data_points
    ]


def test_the_lld_table_25_metrics_are_all_declared() -> None:
    table_25 = {
        "usep_context_assembly_seconds", "usep_package_gate_result_total", "usep_projection_lag_seconds",
        "usep_ingest_freshness_seconds", "usep_quarantine_total", "usep_conflict_open",
        "usep_harness_run_total", "usep_approval_turnaround_seconds", "usep_model_tokens_total",
        "usep_model_cost_usd_total", "usep_graph_degree_class", "usep_policy_decision_total",
    }  # fmt: skip
    assert table_25 <= set(SPEC)


def test_no_metric_uses_an_identifier_or_content_label() -> None:
    from usep.observability.metrics import FORBIDDEN_LABELS

    for name, (_, labels) in SPEC.items():
        assert not labels & FORBIDDEN_LABELS, name


def test_a_counter_is_recorded_with_its_labels(reader_and_metrics) -> None:
    reader, metrics = reader_and_metrics

    metrics.add("usep_quarantine_total", 2, tenant="t1", source_family="jira", reason="Q-SECRET")

    (point,) = _values(reader, "usep_quarantine_total")
    assert point.value == 2
    assert dict(point.attributes) == {"tenant": "t1", "source_family": "jira", "reason": "Q-SECRET"}


def test_an_undeclared_label_is_rejected(reader_and_metrics) -> None:
    _, metrics = reader_and_metrics
    with pytest.raises(ValueError, match="labels must be"):
        metrics.add(
            "usep_quarantine_total", 1, tenant="t1", source_family="jira", reason="Q-SECRET", extra="x"
        )


def test_an_identifier_label_is_rejected(reader_and_metrics) -> None:
    _, metrics = reader_and_metrics
    with pytest.raises(ValueError, match="labels must be"):
        metrics.add("usep_policy_decision_total", 1, decision="allow", policy_version="v1", run_id="r")


def test_a_quarantine_reason_outside_the_six_codes_is_rejected(reader_and_metrics) -> None:
    _, metrics = reader_and_metrics
    with pytest.raises(ValueError, match="not an allowed value"):
        metrics.add("usep_quarantine_total", 1, tenant="t1", source_family="jira", reason="Q-MADE-UP")


def test_an_unknown_metric_is_rejected(reader_and_metrics) -> None:
    _, metrics = reader_and_metrics
    with pytest.raises(KeyError):
        metrics.add("usep_not_a_metric", 1)


def test_a_gauge_keeps_the_last_value(reader_and_metrics) -> None:
    reader, metrics = reader_and_metrics
    metrics.add("usep_projection_lag_seconds", 30, tenant="t1", store="fabric")
    metrics.add("usep_projection_lag_seconds", 700, tenant="t1", store="fabric")

    (point,) = _values(reader, "usep_projection_lag_seconds")
    assert point.value == 700


def test_a_label_value_with_spaces_is_not_a_plain_token(reader_and_metrics) -> None:
    _, metrics = reader_and_metrics
    with pytest.raises(ValueError, match="plain token"):
        metrics.add(
            "usep_context_assembly_seconds", 0.4, tenant="t1", template="PROJ-1 payroll", cache_hit="no"
        )


def test_the_alerts_metrics_are_all_declared() -> None:
    for name in (
        "usep_audit_chain_verify_failures_total",
        "usep_evidence_store_up",
        "usep_queue_oldest_message_age_seconds",
        "usep_dlq_messages",
    ):
        assert name in SPEC


def test_the_audit_failure_counter_is_emitted_when_a_write_fails(reader_and_metrics) -> None:
    import asyncio

    from tests.fakes.audit_store import InMemoryAuditStore
    from tests.fakes.clock import FakeClock

    from usep.observability.audit import AuditPhase, AuditWriteError, AuditWriter

    reader, metrics = reader_and_metrics
    store = InMemoryAuditStore(fail=True)
    writer = AuditWriter(
        store, tenant_id=uuid4(), clock=FakeClock(), actor="svc", component="C-01", metrics=metrics
    )
    with pytest.raises(AuditWriteError):
        asyncio.run(writer.write(action="a", phase=AuditPhase.EVENT, status="ok"))
    (point,) = _values(reader, "usep_audit_write_failures_total")
    assert point.value == 1
