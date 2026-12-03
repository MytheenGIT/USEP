"""The ingestion side reaches observability: log lines bridge to the telemetry handler, source calls are counted,
and a sync binds the ids its logs and metrics carry."""

from __future__ import annotations

import logging
import uuid

from types import SimpleNamespace

import pytest
import structlog
from common.connector_base import ScopeFetch
from common.observer import MetricsObserver, StructlogObserver
from common.source_document import SourceType
from logging_setup import configure_logging
from sync_service import SyncService
from tests.conftest import FakeConnector, RecordingWriter, make_source_document

from usep.ingestion.raw.writer import Outcome, WriteResult
from usep.observability import context, telemetry
from usep.observability.telemetry import OtlpRedaction

TENANT = uuid.uuid4()


class FakeMetrics:
    def __init__(self) -> None:
        self.calls: list[tuple[str, float, dict]] = []

    def add(self, name: str, value: float, **labels: str) -> None:
        self.calls.append((name, value, labels))


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_a_structlog_line_reaches_telemetry_with_only_allow_listed_fields() -> None:
    configure_logging("INFO")
    capture = _Capture()
    logging.getLogger().addHandler(capture)
    try:
        with context.bind(tenant_id="t-1", connector_activity_id="42"):
            structlog.get_logger("usep.source_call").info("source_call", source="jira", secret_note="drop me")
    finally:
        logging.getLogger().removeHandler(capture)

    copy = telemetry._otlp_copy(capture.records[-1])
    assert OtlpRedaction().filter(copy)
    assert copy.getMessage() == "source_call"
    assert (copy.tenant_id, copy.connector_activity_id, copy.source) == ("t-1", "42", "jira")
    assert not hasattr(copy, "secret_note")


def test_source_calls_are_counted_by_family_and_status_class() -> None:
    fake = FakeMetrics()
    observer = MetricsObserver(fake, TENANT, StructlogObserver())

    observer.attempt(source_system="jira", endpoint="/search", status="429", latency_ms=250, retry_count=0, error_type=None)
    observer.retry(source_system="jira", endpoint="/search", reason="HTTP 429 Too Many", delay_s=2.0)
    observer.rate_wait(source_system="jira", lane="live", seconds=0.5)
    observer.dead_letter(source_system="jira", endpoint="/search", reason="TransientError")

    tenant = {"tenant": str(TENANT)}
    assert ("usep_source_attempts_total", 1, tenant | {"source_family": "jira", "status_class": "4xx"}) in fake.calls
    assert ("usep_source_latency_seconds", 0.25, tenant | {"source_family": "jira"}) in fake.calls
    assert ("usep_source_retries_total", 1, tenant | {"source_family": "jira", "reason": "HTTP_429_Too_Many"}) in fake.calls
    assert ("usep_source_rate_wait_seconds", 0.5, tenant | {"source_family": "jira", "lane": "live"}) in fake.calls
    assert ("usep_source_dead_letters_total", 1, tenant | {"source_family": "jira", "reason": "TransientError"}) in fake.calls


def test_a_metric_that_cannot_be_written_never_fails_the_source_call() -> None:
    class Broken:
        def add(self, name: str, value: float, **labels: str) -> None:
            raise ValueError("label is not allowed")

    MetricsObserver(Broken(), TENANT, StructlogObserver()).attempt(
        source_system="jira", endpoint="/x", status="200", latency_ms=1, retry_count=0, error_type=None
    )


@pytest.mark.asyncio
async def test_a_sync_binds_its_tenant_and_activity_for_the_connector_to_see(cursor_manager, audit_writer) -> None:
    seen: list[dict[str, str]] = []

    class Connector(FakeConnector):
        async def fetch_scope(self, scope, cursor):
            seen.append(context.current())
            return ScopeFetch()

    class Writer(RecordingWriter):
        landed: list = []
        bytes_written = 0

    class Registry:
        async def start_activity(self, connector_row_id, activity_id):
            return SimpleNamespace(activity_id=activity_id, sync_type=None, initial_cursor={}, previous_hash=None)

        async def finish_activity(self, activity_row_id, **fields):
            return None

    service = SyncService(
        connectors={"jira": Connector(SourceType.JIRA, [], scopes=["PROJ"])},
        cursor_manager_factory=lambda _store: cursor_manager,
        writer_factory=lambda *_args, **_kw: Writer(),
        audit_writer_factory=lambda _trace_id: audit_writer,
        connector_registry=Registry(),
        tenant_id=TENANT,
    )
    await service.sync_source("jira")

    assert len(seen) == 1 and seen[0]["tenant_id"] == str(TENANT) and seen[0]["connector_activity_id"]


@pytest.mark.asyncio
async def test_a_quarantined_document_is_counted_by_source_and_reason(cursor_manager, audit_writer) -> None:
    fake = FakeMetrics()

    class Quarantine(RecordingWriter):
        landed: list = []
        bytes_written = 0

        async def write(self, source, object_id, payload):
            return WriteResult(Outcome.QUARANTINED, reason="Q-PII")

    service = SyncService(
        connectors={"jira": FakeConnector(SourceType.JIRA, [make_source_document()], scopes=["PROJ"])},
        cursor_manager_factory=lambda _store: cursor_manager,
        writer_factory=lambda *_args, **_kw: Quarantine(),
        audit_writer_factory=lambda _trace_id: audit_writer,
        tenant_id=TENANT,
        metrics=fake,
    )
    await service.sync_source("jira")

    assert fake.calls == [("usep_quarantine_total", 1, {"tenant": str(TENANT), "source_family": "jira", "reason": "Q-PII"})]
