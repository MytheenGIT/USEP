"""Generate the traffic dashboard: request totals, success rate, outcomes and latency, in the layout of an
ingress-controller overview (headline tiles, then time series).

Run: python observability/tools/gen_traffic_dashboard.py. The output is checked in; Grafana provisioning
loads it from observability/grafana/dashboards/ and needs no Python at runtime.

Every query reads `usep_http_requests_total` (labels tenant, service, outcome) and
`usep_context_assembly_seconds` (histogram). Success follows OBS 9.1: `ok` over all outcomes except client errors
and policy denials, so a caller's mistake does not count against the service.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "observability/grafana/dashboards/usep-traffic.json"
DS = {"type": "prometheus", "uid": "prometheus"}
SEL = 'service=~"$service",tenant=~"$tenant"'
COUNTED = 'outcome!="client_error",outcome!="policy_denied"'

OUTCOME_COLORS = {
    "ok": "green",
    "client_error": "yellow",
    "policy_denied": "blue",
    "error_5xx": "red",
    "timeout": "orange",
    "contract_broken": "dark-red",
}


def _target(expr: str, legend: str, ref: str = "A") -> dict[str, Any]:
    return {"refId": ref, "datasource": DS, "expr": expr, "legendFormat": legend, "range": True}


def _stat(
    panel_id: int,
    title: str,
    expr: str,
    unit: str,
    x: int,
    y: int,
    w: int = 3,
    *,
    thresholds: list[dict[str, Any]] | None = None,
    color: str = "fixed",
) -> dict[str, Any]:
    return {
        "id": panel_id,
        "type": "stat",
        "title": title,
        "gridPos": {"h": 4, "w": w, "x": x, "y": y},
        "datasource": DS,
        "targets": [_target(expr, title, "A")],
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "graphMode": "area",
            "colorMode": "background" if thresholds else "value",
            "justifyMode": "center",
            "textMode": "value",
        },
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "decimals": 1 if unit == "percentunit" else 0,
                "color": {"mode": "thresholds" if thresholds else color, "fixedColor": "blue"},
                "thresholds": {"mode": "absolute", "steps": thresholds or [{"color": "blue", "value": None}]},
            },
            "overrides": [],
        },
    }


def _ts(
    panel_id: int,
    title: str,
    targets: list[dict[str, Any]],
    unit: str,
    x: int,
    y: int,
    w: int,
    h: int = 8,
    *,
    stacked: bool = False,
    bars: bool = False,
    overrides: list[dict[str, Any]] | None = None,
    threshold: float | None = None,
) -> dict[str, Any]:
    steps = [{"color": "green", "value": None}]
    if threshold is not None:
        steps.append({"color": "red", "value": threshold})
    return {
        "id": panel_id,
        "type": "timeseries",
        "title": title,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "datasource": DS,
        "targets": targets,
        "options": {
            "legend": {
                "displayMode": "table",
                "placement": "bottom",
                "calcs": ["mean", "max", "lastNotNull"],
            },
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "custom": {
                    "drawStyle": "bars" if bars else "line",
                    "lineWidth": 2,
                    "fillOpacity": 25 if (stacked or bars) else 12,
                    "stacking": {"mode": "normal" if stacked else "none", "group": "A"},
                    "gradientMode": "opacity",
                    "showPoints": "never",
                    "spanNulls": True,
                },
                "thresholds": {"mode": "absolute", "steps": steps},
                "min": 0,
            },
            "overrides": overrides or [],
        },
    }


def _outcome_overrides() -> list[dict[str, Any]]:
    return [
        {
            "matcher": {"id": "byName", "options": outcome},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
        }
        for outcome, color in OUTCOME_COLORS.items()
    ]


def build() -> dict[str, Any]:
    """Return the dashboard model."""
    requests_total = f"sum(increase(usep_http_requests_total{{{SEL}}}[$__range]))"
    counted = f"sum(increase(usep_http_requests_total{{{SEL},{COUNTED}}}[$__range]))"
    ok = f'sum(increase(usep_http_requests_total{{{SEL},outcome="ok"}}[$__range]))'
    success = f"{ok} / {counted}"
    rps = f"sum(rate(usep_http_requests_total{{{SEL}}}[2m]))"

    success_thresholds = [
        {"color": "red", "value": None},
        {"color": "orange", "value": 0.95},
        {"color": "green", "value": 0.99},
    ]
    stats = [
        _stat(1, "Requests (period)", requests_total, "short", 0, 0),
        _stat(2, "% Success (period)", success, "percentunit", 3, 0, thresholds=success_thresholds),
        _stat(3, "Requests / s (2m)", rps, "reqps", 6, 0),
        _stat(4, "OK 2xx-equivalent", ok, "short", 9, 0, color="fixed"),
        _stat(
            5,
            "Client errors 4xx",
            f'sum(increase(usep_http_requests_total{{{SEL},outcome="client_error"}}[$__range]))',
            "short",
            12,
            0,
        ),
        _stat(
            6,
            "Failures 5xx",
            f'sum(increase(usep_http_requests_total{{{SEL},outcome="error_5xx"}}[$__range]))',
            "short",
            15,
            0,
        ),
        _stat(
            7,
            "Timeouts",
            f'sum(increase(usep_http_requests_total{{{SEL},outcome="timeout"}}[$__range]))',
            "short",
            18,
            0,
        ),
        _stat(
            8,
            "Policy denied",
            f'sum(increase(usep_http_requests_total{{{SEL},outcome="policy_denied"}}[$__range]))',
            "short",
            21,
            0,
        ),
    ]

    panels: list[dict[str, Any]] = [*stats]
    panels.append(
        _ts(
            9,
            "Requests per service",
            [_target(f"sum by (service) (rate(usep_http_requests_total{{{SEL}}}[2m]))", "{{service}}")],
            "reqps",
            0,
            4,
            12,
            stacked=True,
        )
    )
    panels.append(
        _ts(
            10,
            "Outcomes over time",
            [_target(f"sum by (outcome) (rate(usep_http_requests_total{{{SEL}}}[2m]))", "{{outcome}}")],
            "reqps",
            12,
            4,
            12,
            stacked=True,
            overrides=_outcome_overrides(),
        )
    )
    panels.append(
        _ts(
            11,
            "Success rate over time (target 99%)",
            [
                _target(
                    f'sum(rate(usep_http_requests_total{{{SEL},outcome="ok"}}[5m])) / sum(rate(usep_http_requests_total{{{SEL},{COUNTED}}}[5m]))',
                    "success",
                )
            ],
            "percentunit",
            0,
            12,
            8,
            threshold=None,
        )
    )
    panels.append(
        _ts(
            12,
            "Total requests per minute",
            [_target(f"sum(increase(usep_http_requests_total{{{SEL}}}[1m]))", "requests")],
            "short",
            8,
            12,
            8,
            bars=True,
        )
    )
    panels.append(
        _ts(
            13,
            "Context assembly latency (p50, p95, p99)",
            [
                _target(
                    f'histogram_quantile({q}, sum by (le) (rate(usep_context_assembly_seconds_bucket{{tenant=~"$tenant"}}[5m])))',
                    f"p{int(q * 100)}",
                    ref,
                )
                for q, ref in ((0.5, "A"), (0.95, "B"), (0.99, "C"))
            ],
            "s",
            16,
            12,
            8,
        )
    )
    panels.append(
        _ts(
            14,
            "Failures by service (5xx and timeouts)",
            [
                _target(
                    f'sum by (service) (rate(usep_http_requests_total{{{SEL},outcome=~"error_5xx|timeout|contract_broken"}}[2m]))',
                    "{{service}}",
                )
            ],
            "reqps",
            0,
            20,
            12,
            stacked=True,
        )
    )
    panels.append(
        _ts(
            15,
            "Share of requests slower than 1.5 s",
            [
                _target(
                    '1 - (sum(rate(usep_context_assembly_seconds_bucket{le="1.5",tenant=~"$tenant"}[5m])) / sum(rate(usep_context_assembly_seconds_count{tenant=~"$tenant"}[5m])))',
                    "slow share",
                )
            ],
            "percentunit",
            12,
            20,
            12,
            threshold=0.05,
        )
    )

    variables = [
        {
            "name": "tenant",
            "label": "Tenant",
            "type": "query",
            "datasource": DS,
            "multi": True,
            "includeAll": True,
            "allValue": ".*",
            "current": {"text": "All", "value": "$__all"},
            "query": {
                "query": "label_values(usep_http_requests_total, tenant)",
                "refId": "PromVariableQuery",
            },
            "refresh": 2,
        },
        {
            "name": "service",
            "label": "Service",
            "type": "query",
            "datasource": DS,
            "multi": True,
            "includeAll": True,
            "allValue": ".*",
            "current": {"text": "All", "value": "$__all"},
            "query": {
                "query": "label_values(usep_http_requests_total, service)",
                "refId": "PromVariableQuery",
            },
            "refresh": 2,
        },
    ]
    return {
        "uid": "usep-traffic",
        "title": "USEP traffic and success rate",
        "tags": ["usep", "traffic"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "10s",
        "time": {"from": "now-3h", "to": "now"},
        "templating": {"list": variables},
        "panels": panels,
    }


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), indent=2) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
