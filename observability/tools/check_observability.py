"""Check the observability configs.

Checks alert severities, runbook anchors, burn-rate thresholds, recording-rule references and
collector pipeline references. Run: python observability/tools/check_observability.py.
"""

from __future__ import annotations

import pathlib
import re
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
BUDGETS = {"context_api_availability": 0.001, "assembly_latency": 0.05, "harness_runtime": 0.005}
FACTORS = {"fast": 14.4, "slow": 6, "leak": 1}
SEVERITIES = {"sev1", "sev2", "sev3", "sev4"}


def _runbook_anchors() -> set[str]:
    text = (ROOT / "runbooks/observability.md").read_text()
    return {
        re.sub(r"[^a-z0-9 -]", "", h.lower()).strip().replace(" ", "-")
        for h in re.findall(r"^## (.+)$", text, flags=re.MULTILINE)
    }


def run_checks() -> tuple[list[str], dict[str, int]]:
    """Return (errors, counts). An empty error list means the configs pass."""
    errors: list[str] = []
    anchors = _runbook_anchors()
    slo_doc = yaml.safe_load((ROOT / "observability/prometheus/slo-rules.yaml").read_text())
    static_doc = yaml.safe_load((ROOT / "observability/prometheus/static-alerts.yaml").read_text())

    recorded = {
        r["record"]
        for doc in (slo_doc, static_doc)
        for g in doc["groups"]
        for r in g["rules"]
        if "record" in r
    }
    alerts = [r for doc in (slo_doc, static_doc) for g in doc["groups"] for r in g["rules"] if "alert" in r]
    for rule in alerts:
        name = rule["alert"]
        labels = rule.get("labels", {})
        if labels.get("severity") not in SEVERITIES:
            errors.append(f"{name}: bad severity")
        url = rule.get("annotations", {}).get("runbook_url", "")
        anchor = url.partition("#")[2]
        if not anchor or anchor not in anchors:
            errors.append(f"{name}: runbook anchor '{anchor}' missing")
        for used in re.findall(r"usep:[a-z_]+:[0-9a-z]+", rule["expr"]):
            if used not in recorded:
                errors.append(f"{name}: unknown recording rule {used}")  # noqa: PERF401
        if "slo" in labels:
            factor, budget = FACTORS.get(labels.get("window")), BUDGETS.get(labels["slo"])
            if factor is None or budget is None:
                errors.append(f"{name}: unknown window or slo label")
            elif f"({factor} * {budget})" not in rule.get("expr", ""):
                errors.append(f"{name}: threshold must be ({factor} * {budget})")

    collector = yaml.safe_load((ROOT / "observability/otel-collector.yaml").read_text())
    defined = {kind: set(collector[kind]) for kind in ("receivers", "processors", "exporters")}
    for pipeline, parts in collector["service"]["pipelines"].items():
        for kind, names in defined.items():
            for ref in parts[kind]:
                if ref not in names:
                    errors.append(f"collector pipeline {pipeline}: unknown {kind[:-1]} {ref}")  # noqa: PERF401

    return errors, {"alerts": len(alerts), "recording_rules": len(recorded), "runbook_anchors": len(anchors)}


def main() -> int:
    """Print the result and return a process exit code."""
    errors, counts = run_checks()
    summary = ", ".join(f"{key}: {value}" for key, value in counts.items())
    print(summary)  # noqa: T201
    print("\n".join(errors) if errors else "all checks passed")  # noqa: T201
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
