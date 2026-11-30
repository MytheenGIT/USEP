from __future__ import annotations

import datetime as dt
import logging
from uuid import uuid4

import pytest
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, InMemoryLogExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from tests.fakes.audit_store import InMemoryAuditStore
from tests.fakes.clock import FakeClock
from tests.fakes.object_store import InMemoryObjectStore

from usep.observability.audit import AuditPhase, AuditWriter, RecordStatus
from usep.observability.log import WITHHELD
from usep.observability.metrics import Metrics
from usep.observability.serverless import flush_on_return
from usep.observability.telemetry import ASSEMBLY_BUCKETS_S, OtlpRedaction, metric_views
from usep.observability.verify import run_verify, sign_checkpoint, verify_from_store

KEY = b"tenant-checkpoint-key-for-tests"  # SYNTHETIC
TENANT = uuid4()


async def _chain(store: InMemoryAuditStore, n: int) -> None:
    writer = AuditWriter(store, tenant_id=TENANT, clock=FakeClock(), actor="svc", component="C-01")
    for i in range(n):
        await writer.write(
            action="object.imported", phase=AuditPhase.EVENT, status=RecordStatus.OK, details={"count": i}
        )


@pytest.mark.asyncio
async def test_a_checkpoint_stays_valid_after_later_writes() -> None:
    store = InMemoryAuditStore()
    await _chain(store, 3)
    checkpoint = sign_checkpoint(TENANT, await store.list_for_tenant(TENANT), KEY)
    await _chain_more(store, 4)

    assert (await verify_from_store(store, TENANT, checkpoint, KEY)).ok


async def _chain_more(store: InMemoryAuditStore, n: int) -> None:
    writer = AuditWriter(store, tenant_id=TENANT, clock=FakeClock(), actor="svc", component="C-01")
    for i in range(n):
        await writer.write(
            action="later", phase=AuditPhase.EVENT, status=RecordStatus.OK, details={"count": i}
        )


@pytest.mark.asyncio
async def test_a_checkpointed_record_that_changed_is_caught() -> None:
    store = InMemoryAuditStore()
    await _chain(store, 3)
    records = await store.list_for_tenant(TENANT)
    checkpoint = sign_checkpoint(TENANT, records, KEY)
    await _chain_more(store, 1)
    # Rebuild the chain from a changed record 2 (the checkpointed record is 3, so change record 3).
    import dataclasses

    store.rows = [
        r if r.chain_seq < 3 else dataclasses.replace(r, details={"count": 999}) for r in store.rows
    ]

    assert not (await verify_from_store(store, TENANT, checkpoint, KEY)).ok


@pytest.mark.asyncio
async def test_a_naive_time_is_refused_before_it_is_hashed() -> None:
    writer = AuditWriter(
        InMemoryAuditStore(), tenant_id=TENANT, clock=FakeClock(), actor="svc", component="C-01"
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        await writer.write(
            action="a", phase=AuditPhase.EVENT, status=RecordStatus.OK, at=dt.datetime(2026, 11, 30, 12)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["evidence_ref", "trace_id"])
async def test_free_text_in_a_chain_field_is_refused(field: str) -> None:
    writer = AuditWriter(
        InMemoryAuditStore(), tenant_id=TENANT, clock=FakeClock(), actor="svc", component="C-01"
    )
    with pytest.raises(ValueError, match="plain identifier"):
        await writer.write(
            action="a", phase=AuditPhase.EVENT, status=RecordStatus.OK, **{field: "Jane Doe salary review"}
        )


def test_the_assembly_histogram_has_the_1_5_second_boundary() -> None:
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], views=metric_views())
    Metrics(provider.get_meter("test")).add(
        "usep_context_assembly_seconds", 1.2, tenant="t1", template="x", cache_hit="no"
    )

    data = reader.get_metrics_data()
    point = data.resource_metrics[0].scope_metrics[0].metrics[0].data.data_points[0]
    assert 1.5 in point.explicit_bounds
    assert 1.5 in ASSEMBLY_BUCKETS_S


def test_the_otlp_path_withholds_a_secret_in_the_message_extras_and_exception() -> None:
    secret = "glpat-" + "d" * 20  # SYNTHETIC, built at runtime
    filter_ = OtlpRedaction()

    record = logging.LogRecord("usep.t", logging.ERROR, __file__, 1, f"token {secret}", None, None)
    assert filter_.filter(record)
    assert record.getMessage() == WITHHELD

    extra = logging.LogRecord("usep.t", logging.INFO, __file__, 1, "ok", None, None)
    extra.object_id = secret
    extra.not_allowed = "anything"
    assert filter_.filter(extra)
    assert extra.object_id == WITHHELD and not hasattr(extra, "not_allowed")

    try:
        raise ValueError(f"leaked {secret}")
    except ValueError:
        import sys

        failed = logging.LogRecord("usep.t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    assert filter_.filter(failed)
    assert failed.exc_info is None
    assert failed.exception_type == "ValueError"  # type, not message
    assert secret not in " ".join(str(v) for v in vars(failed).values())


def test_a_handler_log_is_exported_before_a_lambda_style_return() -> None:
    log_exporter = InMemoryLogExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
    test_logger = logging.getLogger("usep.lambda.test")
    handler = LoggingHandler(logger_provider=provider)
    test_logger.addHandler(handler)
    try:

        @flush_on_return(provider)
        def handler_fn() -> None:
            test_logger.warning("batch done")

        handler_fn()
    finally:
        test_logger.removeHandler(handler)

    assert [r.log_record.body for r in log_exporter.get_finished_logs()] == ["batch done"]


@pytest.mark.asyncio
async def test_a_failed_verify_is_counted_for_the_alert() -> None:
    reader = InMemoryMetricReader()
    metrics = Metrics(MeterProvider(metric_readers=[reader]).get_meter("test"))
    store = InMemoryAuditStore()
    await _chain(store, 2)
    checkpoint = sign_checkpoint(TENANT, await store.list_for_tenant(TENANT), KEY)
    store.rows = store.rows[:1]  # the newest record is removed

    result = await run_verify(store, TENANT, checkpoint, KEY, metrics)

    assert not result.ok
    data = reader.get_metrics_data()
    names = [m.name for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics]
    assert "usep_audit_chain_verify_failures_total" in names


@pytest.mark.asyncio
async def test_a_batch_copy_for_an_empty_run_is_skipped() -> None:
    from usep.observability.verify import write_worm_batch

    assert await write_worm_batch(InMemoryObjectStore(), TENANT, []) is None


def test_every_quarantine_code_has_a_retry_rule() -> None:
    from usep.observability.metrics import QUARANTINE_REASONS, QUARANTINE_RETRY

    assert set(QUARANTINE_RETRY) == set(QUARANTINE_REASONS)


def test_only_the_telemetry_module_imports_an_otlp_exporter() -> None:
    """Structure for Datadog or Dynatrace: the exporter is the only backend-specific code (OBS 1, OB-02)."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[3] / "src/usep/observability"
    offenders = [
        path.name
        for path in root.glob("*.py")
        if path.name != "telemetry.py" and "opentelemetry.exporter" in path.read_text()
    ]
    assert offenders == []
