"""OpenTelemetry setup for one service: traces, metrics and logs over OTLP (OB-02, OB-05).

The OTLP endpoint is read from the standard `OTEL_EXPORTER_OTLP_ENDPOINT` variable. Exporters
buffer and drop under overload, and telemetry failure never stops the platform (HLD 10).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from usep.core.errors import frames_only
from usep.observability import context
from usep.observability.log import ALLOWED_FIELDS, WITHHELD, safe_value
from usep.sensitive.detector import detect

EXPORT_TIMEOUT_S = 2  # per export call, in seconds
# The SLO rules read le="1.5" (assemblies within 1.5 s, HLD Table 21), so 1.5 must be a boundary.
ASSEMBLY_BUCKETS_S = (0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 2.5, 5.0, 10.0, 30.0, 60.0)
_STANDARD_ATTRIBUTES = frozenset(vars(logging.makeLogRecord({})))


def metric_views() -> list[View]:
    """Histogram boundaries the SLO rules depend on. The SDK defaults do not include 1.5 s."""
    return [
        View(
            instrument_name="usep_context_assembly_seconds",
            aggregation=ExplicitBucketHistogramAggregation(ASSEMBLY_BUCKETS_S),
        )
    ]


class OtlpRedaction(logging.Filter):
    """Applies the stdout redaction to records before they leave as OTLP.

    Drops the OpenTelemetry libraries' own warnings (an export failure logged through the exporter would
    otherwise loop), withholds a message or extra that matches a sensitive pattern, keeps only the
    allow-listed extras, and replaces an exception message with its type and frames.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("opentelemetry"):
            return False
        if detect(record.getMessage()).matched:
            record.msg, record.args = WITHHELD, ()
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            record.__dict__["exception_type"] = type(exc).__name__
            record.__dict__["frames"] = safe_value(frames_only(exc))
            record.exc_info = None
            record.exc_text = None
        for key in list(vars(record)):
            if key in _STANDARD_ATTRIBUTES or key in ("exception_type", "frames"):
                continue
            if key in ALLOWED_FIELDS:
                record.__dict__[key] = safe_value(record.__dict__[key])
            else:
                del record.__dict__[key]
        return True


class RedactingLoggingHandler(LoggingHandler):
    """OTLP log handler that sends a redacted copy, so other handlers still see the original record."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            copy = _otlp_copy(record)
            if OtlpRedaction().filter(copy):
                super().emit(copy)
        except Exception:  # a bad log call or an export problem must never break the caller (HLD 10)
            self.handleError(record)


def _otlp_copy(record: logging.LogRecord) -> logging.LogRecord:
    """A copy of `record` carrying the bound context ids, so S3 log lines join on tenant_id and connector_activity_id.
    A structlog event arrives as a dict: its fields become the copy's extras, so the allow-list applies to them."""
    copy = logging.makeLogRecord(dict(vars(record)))
    if isinstance(record.msg, dict):
        fields = dict(record.msg)
        copy.msg, copy.args = str(fields.pop("event", "")), ()
        copy.__dict__.update(fields)
    for key, value in context.current().items():
        copy.__dict__.setdefault(key, value)
    return copy


_installed: Callable[[], None] | None = None


def setup(*, service: str, version: str, component: str, environment: str) -> Callable[[], None]:
    """Install the global tracer, meter and logger providers. Return a function that flushes and stops them.
    The providers are process-wide, so a second call in the same process installs nothing and returns a no-op."""
    global _installed
    if _installed is not None:
        return lambda: None
    resource = Resource.create(
        {
            "service.name": service,
            "service.version": version,
            "deployment.environment": environment,
            "usep.component": component,
        }
    )
    # A short timeout: with the Collector down, each export would otherwise hold the caller for 10 s+.
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=EXPORT_TIMEOUT_S)))
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter(timeout=EXPORT_TIMEOUT_S))],
        views=metric_views(),
    )
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(timeout=EXPORT_TIMEOUT_S))
    )
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(meter_provider)
    set_logger_provider(logger_provider)
    # Logs reach the collector with the trace context, so S3 logs and traces can be joined (section 5.2).
    logging.getLogger().addHandler(RedactingLoggingHandler(logger_provider=logger_provider))

    def shutdown() -> None:
        flush_ms = int(EXPORT_TIMEOUT_S * 1000)
        for provider in (tracer_provider, meter_provider, logger_provider):
            provider.force_flush(flush_ms)
        tracer_provider.shutdown()
        meter_provider.shutdown()
        logger_provider.shutdown()

    _installed = shutdown
    return shutdown
