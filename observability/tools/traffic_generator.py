"""Synthetic traffic for the traffic dashboard: a mix of successful and failing requests.

Sends `usep_http_requests_total` (tenant, service, outcome) and `usep_context_assembly_seconds` through the
collector, so the dashboard has something to show. The outcome mix per service is fixed and documented below,
so the numbers in a demo are predictable. Use a test tenant (the default is `demo`). Never run it against a
real tenant or in production: it writes made-up numbers into the same series.

    PYTHONPATH=src python observability/tools/traffic_generator.py --duration 180 --rps 20
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time

from usep.observability import telemetry
from usep.observability.metrics import default

# Outcome weights per service, in percent. They sum to 100.
MIX: dict[str, dict[str, int]] = {
    "context-engine": {"ok": 92, "client_error": 3, "error_5xx": 3, "timeout": 2},
    "harness-runtime": {"ok": 97, "client_error": 1, "error_5xx": 1, "policy_denied": 1},
    "governance-api": {"ok": 99, "client_error": 1},
}


def pick_outcome(rng: random.Random, service: str) -> str:
    """One outcome for one request, drawn from the service's mix."""
    roll = rng.uniform(0, 100)
    cumulative = 0.0
    for outcome, weight in MIX[service].items():
        cumulative += weight
        if roll < cumulative:
            return outcome
    return "ok"


def latency_seconds(rng: random.Random) -> float:
    """Context assembly latency: most within 1.5 s, a few slower (matches the SLO target)."""
    return rng.lognormvariate(-0.4, 0.6)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="synthetic traffic for the traffic dashboard (test data only)"
    )
    parser.add_argument("--duration", type=int, default=180, help="seconds to run")
    parser.add_argument("--rps", type=int, default=20, help="requests per second")
    parser.add_argument("--tenant", default="demo", help="test tenant label")
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args(argv)

    os.environ.setdefault("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    os.environ.setdefault("OTEL_METRIC_EXPORT_INTERVAL", "5000")  # 5 s, so the panels move during a demo
    shutdown = telemetry.setup(
        service="usep-traffic-generator", version="0.1.0", component="C-17", environment="poc"
    )
    metrics = default()
    rng = random.Random(args.seed)
    services = list(MIX)
    end = time.monotonic() + args.duration
    sent = 0
    try:
        while time.monotonic() < end:
            for _ in range(args.rps):
                service = rng.choice(services)
                metrics.add(
                    "usep_http_requests_total",
                    1,
                    tenant=args.tenant,
                    service=service,
                    outcome=pick_outcome(rng, service),
                )
                sent += 1
                if service == "context-engine":
                    metrics.add(
                        "usep_context_assembly_seconds",
                        latency_seconds(rng),
                        tenant=args.tenant,
                        template="impact_of_change",
                        cache_hit="false",
                    )
            time.sleep(1)
    finally:
        shutdown()
    print(f"sent {sent} requests to tenant {args.tenant}")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main())
