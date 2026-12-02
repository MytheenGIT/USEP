"""Send one commit trace, one error trace, one log line and one metric through the connectors' OpenTelemetry setup.

    OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14317 DEPLOY_ENV=poc .venv/bin/python observability/tools/send_test_telemetry.py

The collector keeps traces for 30 seconds (tail sampling) before writing them, so check S3 after about 45 seconds.
"""

from __future__ import annotations

import logging
import uuid

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from usep.observability import metrics
from usep.observability.telemetry import setup


def main() -> int:
    shutdown = setup(service="usep-connectors", version="0.1.0", component="C-01", environment="poc")
    tenant = "demo"
    tracer = trace.get_tracer("usep.test")
    with tracer.start_as_current_span("ingest.raw_write") as span:
        span.set_attribute("usep.tier", "commit")
        span.set_attribute("usep.tenant_id", tenant)
        span.set_attribute("usep.source", "jira")
        span.set_attribute("usep.outcome", "written")
    with tracer.start_as_current_span("ingest.raw_write") as span:
        span.set_attribute("usep.tier", "read")
        span.set_attribute("usep.tenant_id", tenant)
        span.set_attribute("usep.outcome", "failed")
        span.set_status(Status(StatusCode.ERROR, "upstream 503"))
    logging.getLogger("usep.connectors").warning(
        "object quarantined",
        extra={"tenant_id": tenant, "outcome": "quarantined", "reason_code": "Q-SECRET", "source": "jira",
               "object_id": "PAY-1042", "run_id": str(uuid.uuid4())},
    )
    metrics.default().add("usep_quarantine_total", 1, tenant=tenant, source_family="jira", reason="Q-SECRET")
    shutdown()
    print("test telemetry sent")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
