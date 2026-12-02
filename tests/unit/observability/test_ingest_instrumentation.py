from __future__ import annotations

from uuid import uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from tests.fakes.audit import InMemoryAudit
from tests.fakes.clock import FakeClock
from tests.fakes.event_bus import InMemoryEventBus
from tests.fakes.key_store import InMemoryKeyEncryption
from tests.fakes.object_store import InMemoryObjectStore
from tests.fakes.quarantine import InMemoryQuarantine
from tests.fakes.raw_index import InMemoryRawIndex

from usep.ingestion.raw.writer import RawPayloadWriter
from usep.observability import ingest
from usep.observability.metrics import Metrics

TENANT = uuid4()
RUN = uuid4()


def _writer() -> RawPayloadWriter:
    return RawPayloadWriter(
        InMemoryRawIndex(),
        InMemoryObjectStore(),
        InMemoryKeyEncryption(),
        InMemoryEventBus(),
        InMemoryQuarantine(),
        InMemoryAudit(),
        FakeClock(),
        TENANT,
        RUN,
    )


def _envelope() -> dict:
    return {"_usep": {"object_type": "issue", "scope_id": "PROJ", "checkpoint": "c1"}}


@pytest.fixture
def telemetry(monkeypatch: pytest.MonkeyPatch):
    spans = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(spans))
    reader = InMemoryMetricReader()
    catalogue = Metrics(MeterProvider(metric_readers=[reader]).get_meter("test"))
    monkeypatch.setattr(ingest, "tracer", lambda: tracer_provider.get_tracer("test"))
    monkeypatch.setattr(ingest, "_catalogue", catalogue)
    return spans, reader


@pytest.mark.asyncio
async def test_each_write_gets_one_span_with_source_and_outcome_but_no_object_id(telemetry) -> None:
    spans, _ = telemetry

    result = await _writer().write("jira", "PROJ-SECRETISH-1", {"summary": "v1", **_envelope()})

    (span,) = spans.get_finished_spans()
    assert span.name == "ingest.raw_write"
    assert span.attributes["usep.source"] == "jira"
    assert span.attributes["usep.outcome"] == str(result.outcome)
    assert "PROJ-SECRETISH-1" not in str(dict(span.attributes))


@pytest.mark.asyncio
async def test_a_quarantined_object_is_counted_by_reason(telemetry) -> None:
    _, reader = telemetry
    payload = {"note": "pan ABCDE1234F here", **_envelope()}  # SYNTHETIC: a PAN-shaped value

    result = await _writer().write("jira", "PROJ-1", payload)

    assert str(result.outcome) == "quarantined"
    data = reader.get_metrics_data()
    points = [
        p
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for m in sm.metrics
        if m.name == "usep_quarantine_total"
        for p in m.data.data_points
    ]
    (point,) = points
    assert point.value == 1
    assert dict(point.attributes)["source_family"] == "jira"


@pytest.mark.asyncio
async def test_a_written_object_is_not_counted_as_quarantined(telemetry) -> None:
    _, reader = telemetry

    await _writer().write("jira", "PROJ-2", {"summary": "clean", **_envelope()})

    assert reader.get_metrics_data() is None or all(
        m.name != "usep_quarantine_total"
        for rm in reader.get_metrics_data().resource_metrics
        for sm in rm.scope_metrics
        for m in sm.metrics
    )


@pytest.mark.asyncio
async def test_a_bad_source_name_never_changes_the_write_result(telemetry) -> None:
    _, _ = telemetry
    payload = {"note": "pan ABCDE1234F here", **_envelope()}  # SYNTHETIC

    result = await _writer().write("Google Drive!", "PROJ-3", payload)

    assert str(result.outcome) == "quarantined"  # the write stands even though the label is refused
