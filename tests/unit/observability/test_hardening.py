from __future__ import annotations

import logging
from uuid import uuid4

from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, InMemoryLogExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from usep.observability.log import WITHHELD
from usep.observability.metrics import Metrics
from usep.observability.serverless import flush_on_return
from usep.observability.telemetry import ASSEMBLY_BUCKETS_S, OtlpRedaction, metric_views

KEY = b"tenant-checkpoint-key-for-tests"  # SYNTHETIC
TENANT = uuid4()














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


def test_a_bad_log_call_never_raises_into_the_caller() -> None:
    import logging

    from opentelemetry.sdk._logs import LoggerProvider

    from usep.observability.telemetry import RedactingLoggingHandler

    handler = RedactingLoggingHandler(logger_provider=LoggerProvider())
    record = logging.LogRecord("usep", logging.INFO, __file__, 1, "batch %s of %s", ("3",), None)
    handler.emit(record)  # mismatched format arguments: must report, not raise
