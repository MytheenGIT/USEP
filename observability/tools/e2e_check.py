"""End-to-end check of the PoC stack (Phase 1 done criterion, USEP_Observability 12).

Emits one commit-class trace with a log line and a metric through the Collector, then reads the
same trace back from Tempo, the log from Loki and the metric from Prometheus. Passes only if the
log's trace_id equals the trace's id.

Run with the PoC profile up (platform-iac/profiles/poc). Exit code 0 means the chain works.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import urllib.parse
import urllib.request
from uuid import uuid4

from opentelemetry import trace

from usep.observability import context, log, metrics, telemetry

SERVICE = "usep-e2e"
TENANT = "e2e-tenant"
TEMPO = "http://localhost:3200"
LOKI = "http://localhost:3100"
PROMETHEUS = "http://localhost:9090"
WAIT_SECONDS = 90


def _get_json(url: str) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - fixed local URLs
            return json.loads(response.read())
    except (OSError, ValueError):
        return None


def _wait(check, label: str) -> object:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(3)
    raise SystemExit(f"FAIL: {label} did not appear within {WAIT_SECONDS}s")


def emit() -> str:
    """Send one trace, one log line and one metric. Return the trace id as 32 hex characters."""
    os.environ.setdefault("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    shutdown = telemetry.setup(service=SERVICE, version="0.0.1", component="C-01", environment="poc")
    log.configure(service=SERVICE, version="0.0.1", component="C-01")
    tracer = trace.get_tracer("usep.e2e")
    run_id = str(uuid4())
    with context.bind(tenant_id=TENANT, run_id=run_id), tracer.start_as_current_span("e2e.request") as span:
        span.set_attribute("usep.tier", "commit")  # the tail sampler keeps all commit-class traces
        span.set_attribute("usep.run_id", run_id)
        logging.getLogger("usep.e2e").warning("e2e test request", extra={"outcome": "ok"})
        metrics.default().add("usep_http_requests_total", 1, tenant=TENANT, service="e2e", outcome="ok")
        trace_id = format(span.get_span_context().trace_id, "032x")
    shutdown()
    return trace_id


def main() -> int:
    """Emit, then verify the three signals and the trace id join."""
    trace_id = emit()
    print(f"emitted trace {trace_id}")

    _wait(lambda: _get_json(f"{TEMPO}/api/traces/{trace_id}"), "trace in Tempo")
    print("ok: trace readable in Tempo")

    query = urllib.parse.quote(f'{{service_name="{SERVICE}"}} |= "e2e test request"')
    end_ns = time.time_ns()
    start_ns = end_ns - 15 * 60 * 1_000_000_000

    def loki_streams() -> list[dict] | None:
        data = _get_json(
            f"{LOKI}/loki/api/v1/query_range?query={query}&start={start_ns}&end={end_ns}&limit=50"
        )
        streams = (data or {}).get("data", {}).get("result", [])
        return [stream.get("stream", {}) for stream in streams if stream.get("values")] or None

    streams = _wait(loki_streams, "log line in Loki")
    # Loki keeps trace_id as a stream label for OTLP logs.
    if not any(stream.get("trace_id") == trace_id for stream in streams):
        print("FAIL: no Loki stream for this log carries this trace_id", file=sys.stderr)
        return 1
    print("ok: log in Loki carries the same trace_id")

    prom = urllib.parse.quote(f'usep_http_requests_total{{tenant="{TENANT}"}}')

    def metric_value() -> bool:
        data = _get_json(f"{PROMETHEUS}/api/v1/query?query={prom}")
        return bool((data or {}).get("data", {}).get("result"))

    _wait(metric_value, "metric in Prometheus")
    print("ok: metric in Prometheus")
    print("PASS: one trace, its log and its metric are visible end to end")
    return 0


if __name__ == "__main__":
    sys.exit(main())
