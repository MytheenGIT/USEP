from __future__ import annotations

import json
import logging

import pytest
from opentelemetry.sdk.trace import TracerProvider

from usep.observability import context
from usep.observability.log import JsonFormatter


def _format(message: str, **extra: object) -> dict:
    record = logging.LogRecord("usep", logging.INFO, __file__, 1, message, None, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return json.loads(JsonFormatter(service="usep-test", version="0.0.1", component="C-01").format(record))


def test_every_line_has_the_service_identity_and_the_bound_context() -> None:
    with context.bind(tenant_id="t-1", run_id="r-1"):
        line = _format("object quarantined")

    assert line["event"] == "object quarantined"
    assert (line["service"], line["version"], line["component"]) == ("usep-test", "0.0.1", "C-01")
    assert (line["tenant_id"], line["run_id"]) == ("t-1", "r-1")


def test_fields_outside_the_allow_list_are_dropped() -> None:
    line = _format("ok", object_id="PROJ-1", prompt="write me a poem", source_content="secret body")

    assert line["object_id"] == "PROJ-1"
    assert "prompt" not in line
    assert "source_content" not in line


def _fail(secret: str) -> None:
    raise ValueError(f"token {secret} leaked")


def test_an_exception_is_logged_as_type_and_frames_never_the_message() -> None:
    secret = "glpat-" + "a" * 20  # SYNTHETIC, built at runtime so no source line holds it
    try:
        _fail(secret)
    except ValueError as exc:
        record = logging.LogRecord(
            "usep", logging.ERROR, __file__, 1, "failed", None, (type(exc), exc, exc.__traceback__)
        )
    line = json.loads(JsonFormatter(service="s", version="v", component="C-01").format(record))

    assert line["exception_type"] == "ValueError"
    assert "frames" in line
    assert secret not in json.dumps(line)


def test_trace_id_joins_the_log_line_to_its_span() -> None:
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("request") as span:
        line = _format("inside span")

    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")


def test_unbound_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="not a context key"), context.bind(prompt="x"):
        pass


def test_a_message_holding_a_secret_shape_is_withheld() -> None:
    secret = "glpat-" + "b" * 20  # SYNTHETIC, built at runtime
    line = _format(f"auth failed for {secret}")

    assert line["event"] == "message withheld: matched a sensitive-data pattern"
    assert secret not in json.dumps(line)


def test_the_fields_the_ingestion_writer_passes_are_kept() -> None:
    line = _format("audit record failed", action="object.imported", exception_type="ConnectionError")

    assert (line["action"], line["exception_type"]) == ("object.imported", "ConnectionError")


def test_the_loki_trace_link_matches_a_formatted_line() -> None:
    import re

    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("request"):
        raw = JsonFormatter(service="s", version="v", component="C-01").format(
            logging.LogRecord("usep", logging.INFO, __file__, 1, "hi", None, None)
        )
    # The regex in observability/grafana/provisioning/datasources/datasources.yaml (derivedFields).
    assert re.search(r'"trace_id":"(\w+)"', raw)


def test_a_secret_in_an_allow_listed_extra_is_withheld() -> None:
    secret = "glpat-" + "c" * 20  # SYNTHETIC, built at runtime
    line = _format("object imported", object_id=secret)

    assert line["object_id"] == "message withheld: matched a sensitive-data pattern"
    assert secret not in json.dumps(line)
