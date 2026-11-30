"""Generate the SLO dashboard from the same SLO recording rules that Prometheus evaluates.

Run: python observability/tools/gen_slo_dashboard.py. The output is checked in, so Grafana
provisioning does not need Python at runtime.
"""

from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "observability/grafana/dashboards/usep-slo.json"

SLOS = [
    ("Context API error ratio (1h)", "usep:context_api_error_ratio:1h", 0.001),
    ("Context API error ratio (6h)", "usep:context_api_error_ratio:6h", 0.001),
    ("Assembly slow ratio (1h)", "usep:assembly_slow_ratio:1h", 0.05),
    ("Assembly slow ratio (6h)", "usep:assembly_slow_ratio:6h", 0.05),
    ("Harness failed ratio (1h)", "usep:harness_failed_ratio:1h", 0.005),
    ("Harness failed ratio (6h)", "usep:harness_failed_ratio:6h", 0.005),
]


def _panel(panel_id: int, title: str, expr: str, budget: float, x: int, y: int) -> dict:
    return {
        "id": panel_id,
        "type": "timeseries",
        "title": title,
        "gridPos": {"h": 8, "w": 12, "x": x, "y": y},
        "datasource": {"type": "prometheus", "uid": "prometheus"},
        "targets": [
            {"refId": "A", "expr": expr, "legendFormat": "error ratio"},
            {"refId": "B", "expr": str(budget), "legendFormat": "budget (1 - target)"},
        ],
        "fieldConfig": {"defaults": {"unit": "percentunit"}, "overrides": []},
    }


def build() -> dict:
    """Return the dashboard model."""
    panels = [
        _panel(index + 1, title, expr, budget, (index % 2) * 12, (index // 2) * 8)
        for index, (title, expr, budget) in enumerate(SLOS)
    ]
    panels.append(
        {
            "id": len(panels) + 1,
            "type": "timeseries",
            "title": "Telemetry: collector up",
            "gridPos": {"h": 8, "w": 12, "x": 0, "y": (len(panels) // 2) * 8},
            "datasource": {"type": "prometheus", "uid": "prometheus"},
            "targets": [{"refId": "A", "expr": 'up{job="otel-collector"}', "legendFormat": "collector"}],
        }
    )
    return {
        "uid": "usep-slo",
        "title": "USEP SLOs",
        "tags": ["usep", "slo"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "30s",
        "time": {"from": "now-6h", "to": "now"},
        "panels": panels,
    }


INGESTION_PANELS = [
    ("Source attempts by status class", "sum by (status_class) (rate(usep_source_attempts_total[5m]))"),
    ("Source retries by reason", "sum by (reason) (rate(usep_source_retries_total[5m]))"),
    ("Dead letters by source (1h)", "sum by (source_family) (increase(usep_source_dead_letters_total[1h]))"),
    (
        "Rate wait p95 by lane",
        "histogram_quantile(0.95, sum by (le, lane) (rate(usep_source_rate_wait_seconds_bucket[5m])))",
    ),
    ("Quarantined objects by reason (1h)", "sum by (reason) (increase(usep_quarantine_total[1h]))"),
    ("Tenant spend ratio, 30 days", "usep:tenant_spend_ratio:30d"),
]


def build_ingestion() -> dict:
    """Return the ingestion dashboard model: retries, dead letters, rate waits, quarantines and spend."""
    panels = []
    for index, (title, expr) in enumerate(INGESTION_PANELS):
        panels.append(
            {
                "id": index + 1,
                "type": "timeseries",
                "title": title,
                "gridPos": {"h": 8, "w": 12, "x": (index % 2) * 12, "y": (index // 2) * 8},
                "datasource": {"type": "prometheus", "uid": "prometheus"},
                "targets": [
                    {
                        "refId": "A",
                        "expr": expr,
                        "legendFormat": "{{reason}}{{status_class}}{{source_family}}{{lane}}",
                    }
                ],
            }
        )
    return {
        "uid": "usep-ingestion",
        "title": "USEP ingestion",
        "tags": ["usep", "ingestion"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "30s",
        "time": {"from": "now-6h", "to": "now"},
        "panels": panels,
    }


INGESTION_OUT = ROOT / "observability/grafana/dashboards/usep-ingestion.json"


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), indent=2) + "\n")
    INGESTION_OUT.write_text(json.dumps(build_ingestion(), indent=2) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)} and {INGESTION_OUT.relative_to(ROOT)}")
