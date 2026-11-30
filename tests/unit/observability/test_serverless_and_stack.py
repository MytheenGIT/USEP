from __future__ import annotations

import importlib.util
import pathlib

import pytest
import yaml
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


def test_the_poc_compose_profile_mounts_only_files_that_exist() -> None:
    compose = yaml.safe_load((ROOT / "platform-iac/profiles/poc/docker-compose.yml").read_text())
    missing = []
    for service in compose["services"].values():
        for volume in service.get("volumes", []):
            source = volume.split(":")[0]
            if source.startswith("../") or source.startswith("./"):
                path = (ROOT / "platform-iac/profiles/poc" / source).resolve()
                if not path.exists() and not source.startswith("./secrets"):
                    missing.append(source)
    assert missing == []


def test_the_generated_dashboard_matches_the_generator() -> None:
    spec = importlib.util.spec_from_file_location("gen", ROOT / "observability/tools/gen_slo_dashboard.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    import json

    checked_in = json.loads((ROOT / "observability/grafana/dashboards/usep-slo.json").read_text())
    assert checked_in == module.build()
    ingestion = json.loads((ROOT / "observability/grafana/dashboards/usep-ingestion.json").read_text())
    assert ingestion == module.build_ingestion()


def test_poc_ports_are_bound_to_localhost_only() -> None:
    compose = yaml.safe_load((ROOT / "platform-iac/profiles/poc/docker-compose.yml").read_text())
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), name


def test_grafana_reads_the_admin_password_from_a_file() -> None:
    compose = yaml.safe_load((ROOT / "platform-iac/profiles/poc/docker-compose.yml").read_text())
    env = compose["services"]["grafana"]["environment"]
    assert "GF_SECURITY_ADMIN_PASSWORD__FILE" in env


def test_the_otlp_log_stream_drops_the_opentelemetry_libraries_own_warnings() -> None:
    import logging

    from usep.observability.telemetry import OtlpRedaction

    keep = logging.LogRecord("usep.ingest", logging.INFO, __file__, 1, "ok", None, None)
    drop = logging.LogRecord("opentelemetry.exporter.otlp", logging.WARNING, __file__, 1, "retry", None, None)
    assert OtlpRedaction().filter(keep) is True
    assert OtlpRedaction().filter(drop) is False
