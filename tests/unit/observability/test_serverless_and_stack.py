from __future__ import annotations

import pathlib

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from usep.observability.serverless import flush_on_return

ROOT = pathlib.Path(__file__).resolve().parents[3]


def test_spans_are_exported_before_a_lambda_style_handler_returns() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    tracer = provider.get_tracer("worker")

    @flush_on_return(provider)
    def handler(event: dict) -> str:
        with tracer.start_as_current_span("ingest"):
            return event["id"]

    assert handler({"id": "x"}) == "x"
    assert [s.name for s in exporter.get_finished_spans()] == ["ingest"]


def test_a_failing_handler_still_flushes_its_telemetry() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    tracer = provider.get_tracer("worker")

    @flush_on_return(provider)
    def handler() -> None:
        with tracer.start_as_current_span("failing"):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        handler()
    assert [s.name for s in exporter.get_finished_spans()] == ["failing"]










def test_the_otlp_log_stream_drops_the_opentelemetry_libraries_own_warnings() -> None:
    import logging

    from usep.observability.telemetry import OtlpRedaction

    keep = logging.LogRecord("usep.ingest", logging.INFO, __file__, 1, "ok", None, None)
    drop = logging.LogRecord("opentelemetry.exporter.otlp", logging.WARNING, __file__, 1, "retry", None, None)
    assert OtlpRedaction().filter(keep) is True
    assert OtlpRedaction().filter(drop) is False
