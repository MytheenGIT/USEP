"""The metric catalogue (USEP_Observability 6.3, 6.4) with a label check on every write.

Labels never carry identifiers that grow without limit or content (OB-04, OB-11). `add` rejects
any label that is not declared for the metric, so a new label needs a change to this file.
"""

from __future__ import annotations

import re
from typing import Final

from opentelemetry import metrics as otel_metrics
from opentelemetry.metrics import Meter

# A label value is a short token: no spaces, no free text (see the per-label allow-lists below).
_LABEL_VALUE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# name -> (kind, allowed labels). Table 25 of the LLD, plus the metrics the SLO rules read.
SPEC: Final[dict[str, tuple[str, frozenset[str]]]] = {
    "usep_context_assembly_seconds": ("histogram", frozenset({"tenant", "template", "cache_hit"})),
    "usep_package_gate_result_total": ("counter", frozenset({"tenant", "gate", "result"})),
    "usep_projection_lag_seconds": ("gauge", frozenset({"tenant", "store"})),
    "usep_ingest_freshness_seconds": ("histogram", frozenset({"tenant", "source_family"})),
    "usep_quarantine_total": ("counter", frozenset({"tenant", "source_family", "reason"})),
    "usep_conflict_open": ("gauge", frozenset({"tenant", "domain", "decision_critical"})),
    "usep_harness_run_total": ("counter", frozenset({"tenant", "harness", "state"})),
    "usep_approval_turnaround_seconds": ("histogram", frozenset({"tenant", "tier"})),
    "usep_model_tokens_total": ("counter", frozenset({"tenant", "model", "purpose"})),
    "usep_model_cost_usd_total": ("counter", frozenset({"tenant", "model"})),
    "usep_graph_degree_class": ("gauge", frozenset({"tenant", "domain", "class"})),
    "usep_policy_decision_total": ("counter", frozenset({"decision", "policy_version"})),
    # Read by the SLO rules. PROPOSED: not in the LLD metric list; `service` is the SLO's service name.
    "usep_http_requests_total": ("counter", frozenset({"tenant", "service", "outcome"})),
    # PROPOSED: audit write failures, by location (primary or secondary).
    "usep_audit_write_failures_total": ("counter", frozenset({"tenant", "location"})),
    # PROPOSED: detail values replaced by "withheld" because they matched a secret or personal-data shape.
    "usep_audit_withheld_total": ("counter", frozenset({"tenant"})),
    # PROPOSED, read by the static alerts. Each needs its emitter before the alert can fire.
    "usep_audit_chain_verify_failures_total": ("counter", frozenset({"tenant"})),
    "usep_evidence_store_up": ("gauge", frozenset({"tenant"})),
    "usep_queue_oldest_message_age_seconds": ("gauge", frozenset({"tenant", "queue"})),
    "usep_dlq_messages": ("gauge", frozenset({"tenant", "queue"})),
    # PROPOSED: the monthly model-spend budget per tenant (HLD 13), set from configuration. Amount: open question.
    "usep_tenant_budget_usd": ("gauge", frozenset({"tenant"})),
    # PROPOSED, Phase 3: ingestion observer (runtime/observer.py). No endpoint label: it can carry an id.
    "usep_source_attempts_total": ("counter", frozenset({"tenant", "source_family", "status_class"})),
    "usep_source_latency_seconds": ("histogram", frozenset({"tenant", "source_family"})),
    "usep_source_rate_wait_seconds": ("histogram", frozenset({"tenant", "source_family", "lane"})),
    "usep_source_retries_total": ("counter", frozenset({"tenant", "source_family", "reason"})),
    "usep_source_deferred_total": ("counter", frozenset({"tenant", "source_family"})),
    "usep_source_dead_letters_total": ("counter", frozenset({"tenant", "source_family", "reason"})),
    # PROPOSED: restricted values the telemetry scanner found (should always be zero).
    "usep_telemetry_restricted_value_total": ("counter", frozenset({"tenant"})),
}

# Labels no metric may use: identifiers that grow without limit, and content.
FORBIDDEN_LABELS: Final = frozenset(
    {
        "run_id",
        "package_id",
        "trace_id",
        "object_id",
        "object_key",
        "content_hash",
        "event_id",
        "actor",
        "prompt",
    }
)

# The six quarantine reason codes (LLD 4.5, Table 13). The ingestion writer still passes plain strings.
QUARANTINE_REASONS: Final = frozenset({"Q-SCHEMA", "Q-PII", "Q-SECRET", "Q-LINK", "Q-VERSION", "Q-SIZE"})
# When a quarantined object may be retried (OBS 10.1, LLD Table 13). Q-SECRET and Q-PII need an owner decision.
QUARANTINE_RETRY: Final[dict[str, str]] = {
    "Q-SCHEMA": "after connector or mapping fix",
    "Q-SECRET": "only when the owner confirms redaction",
    "Q-PII": "only with an approved DPIA",
    "Q-LINK": "after steward decision",
    "Q-VERSION": "after source fix",
    "Q-SIZE": "retried with summary",
}

ALLOWED_VALUES: Final[dict[tuple[str, str], frozenset[str]]] = {
    ("usep_quarantine_total", "reason"): QUARANTINE_REASONS,
    ("usep_harness_run_total", "state"): frozenset(
        {"COMPLETED", "ESCALATED", "FAILED_PLATFORM", "FAILED_POLICY", "CANCELLED"}
    ),
}


class Metrics:
    """One instrument per catalogue entry, checked against `SPEC` on every write."""

    def __init__(self, meter: Meter) -> None:
        """Create every instrument on `meter`."""
        self._instruments: dict[str, object] = {}
        for name, (kind, _) in SPEC.items():
            self._instruments[name] = _create(meter, name, kind)

    def add(self, name: str, value: float, **labels: str) -> None:
        """Record `value` on metric `name` with exactly the labels the catalogue declares."""
        if name not in SPEC:
            raise KeyError(f"unknown metric: {name}")
        kind, allowed = SPEC[name]
        if set(labels) != allowed:
            raise ValueError(f"{name}: labels must be {sorted(allowed)}, got {sorted(labels)}")
        if FORBIDDEN_LABELS & set(labels):
            raise ValueError(f"{name}: identifier labels are not allowed")
        for label, text in labels.items():
            if not _LABEL_VALUE.fullmatch(str(text)):
                raise ValueError(f"{name}: {label} value is not a short plain token")
        for label, value_set in ((k[1], v) for k, v in ALLOWED_VALUES.items() if k[0] == name):
            if labels[label] not in value_set:
                raise ValueError(f"{name}: {label}={labels[label]!r} is not an allowed value")
        attributes = {key: str(val) for key, val in labels.items()}
        instrument = self._instruments[name]
        if kind == "counter":
            instrument.add(value, attributes)  # type: ignore[attr-defined]
        elif kind == "histogram":
            instrument.record(value, attributes)  # type: ignore[attr-defined]
        else:
            instrument.set(value, attributes)  # type: ignore[attr-defined]


def _create(meter: Meter, name: str, kind: str) -> object:
    if kind == "counter":
        return meter.create_counter(name)
    if kind == "histogram":
        return meter.create_histogram(name)
    return meter.create_gauge(name)


def default() -> Metrics:
    """The catalogue on the globally installed meter provider."""
    return Metrics(otel_metrics.get_meter("usep"))
