"""Telemetry for the ingestion writer (Phase 3, "ingestion first", USEP_Observability 12).

Uses the OpenTelemetry API only, so the ingestion code does not depend on the SDK. Without a configured
SDK both calls are no-ops. Span attributes carry the source, the tenant (a metric label in OBS 6.3) and
the outcome. They never carry the object id or any content (OBS 10).
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from opentelemetry import trace

from usep.observability.metrics import Metrics, default

_QUARANTINED = "quarantined"
logger = logging.getLogger(__name__)
_catalogue: Metrics | None = None


class _WriteResult(Protocol):
    outcome: Any
    reason: str


class _Writer(Protocol):
    _tenant_id: Any


def tracer() -> trace.Tracer:
    """The tracer for ingestion spans. A function so tests can replace it."""
    return trace.get_tracer("usep.ingestion")


def _metrics() -> Metrics:
    global _catalogue  # noqa: PLW0603 - one catalogue per process, created on first use
    if _catalogue is None:
        _catalogue = default()
    return _catalogue


def count_audit_refusal(tenant: str) -> None:
    """Count an import whose audit record was refused, so the gap shows on a dashboard, not only in logs."""
    try:
        _metrics().add("usep_audit_write_failures_total", 1, tenant=tenant, location="import")
    except Exception:  # noqa: BLE001 - telemetry must never change the write's result
        logger.warning("audit refusal metric skipped")


def _count_quarantine(tenant: str, source: str, reason: str) -> None:
    """Count a quarantine. Telemetry must never change the write's result, so a bad label is only logged."""
    try:
        _metrics().add("usep_quarantine_total", 1, tenant=tenant, source_family=source, reason=reason)
    except ValueError:  # e.g. a source name that is not a plain token; the write itself still stands
        logger.warning("quarantine metric skipped: source name is not a plain token")


def instrumented_write[R](
    method: Callable[..., Awaitable[R]],
) -> Callable[..., Awaitable[R]]:
    """Wrap `RawPayloadWriter.write`: one span per object, and a quarantine count per quarantined object."""

    @functools.wraps(method)
    async def wrapper(self: _Writer, source: str, source_object_id: str, raw_payload: dict[str, Any]) -> R:
        with tracer().start_as_current_span("ingest.raw_write") as span:
            span.set_attribute("usep.source", source)
            span.set_attribute("usep.tenant_id", str(self._tenant_id))
            result: _WriteResult = await method(self, source, source_object_id, raw_payload)  # type: ignore[assignment]
            outcome = str(result.outcome)
            span.set_attribute("usep.outcome", outcome)
            if outcome == _QUARANTINED and result.reason:
                _count_quarantine(str(self._tenant_id), source, result.reason)
            return result  # type: ignore[return-value]

    return wrapper
