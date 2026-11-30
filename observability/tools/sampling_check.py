"""Live sampling check for OB-03: 100% of commit-class traces, about 10% of the rest.

Sends 200 ordinary traces and 20 commit-class traces through the collector, waits for the tail-sampling
decision (30 s), then counts what Tempo kept. Pass: every commit-class trace is kept, and the ordinary
share is within a band around 10% (the sampler is probabilistic, so the band is wide enough to avoid flakes).

Run with the PoC stack up:  PYTHONPATH=src python observability/tools/sampling_check.py
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from uuid import uuid4

from opentelemetry import trace

from usep.observability import telemetry

SERVICE = f"usep-sample-{uuid4().hex[:8]}"
TEMPO = "http://localhost:3200"
ORDINARY = 200
COMMIT = 20
DECISION_WAIT_S = 45
BAND = (0.04, 0.20)  # ordinary share accepted as "about 10%"


def emit() -> None:
    os.environ.setdefault("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    shutdown = telemetry.setup(service=SERVICE, version="0.0.1", component="C-01", environment="poc")
    tracer = trace.get_tracer("usep.sampling")
    for _ in range(ORDINARY):
        with tracer.start_as_current_span("read.request") as span:
            span.set_attribute("usep.tier", "read")
    for _ in range(COMMIT):
        with tracer.start_as_current_span("commit.request") as span:
            span.set_attribute("usep.tier", "commit")
    shutdown()


def kept_by_tier() -> dict[str, int]:
    counts = {}
    for tier in ("commit", "read"):
        query = urllib.parse.urlencode({"tags": f"service.name={SERVICE} usep.tier={tier}", "limit": 1000})
        with urllib.request.urlopen(f"{TEMPO}/api/search?{query}", timeout=10) as response:  # noqa: S310 - local
            counts[tier] = len(json.loads(response.read()).get("traces", []))
    return counts


def main() -> int:
    emit()
    time.sleep(DECISION_WAIT_S)
    counts = kept_by_tier()
    commit, ordinary = counts["commit"], counts["read"]
    share = ordinary / ORDINARY
    print(f"commit-class kept: {commit}/{COMMIT}")  # noqa: T201
    print(f"ordinary kept: {ordinary}/{ORDINARY} ({share:.1%}, target about 10%)")  # noqa: T201
    ok = commit == COMMIT and BAND[0] <= share <= BAND[1]
    print("PASS" if ok else "FAIL")  # noqa: T201
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
