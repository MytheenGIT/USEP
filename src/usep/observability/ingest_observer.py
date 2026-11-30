"""OpenTelemetry implementation of the ingestion observer port (Phase 3; runtime/observer.py).

The endpoint is not a metric label: a source URL can carry an object id, and labels must never carry
identifiers (OBS 6.3). Status is reduced to its class (2xx, 4xx, 5xx, error). The tenant comes from the
bound context, or "unbound" when no tenant is bound. A metric that cannot be written is logged and
dropped, because telemetry must never break a retry.
"""

from __future__ import annotations

import logging
from datetime import datetime

from usep.observability import context
from usep.observability.metrics import Metrics, default

logger = logging.getLogger(__name__)
_catalogue: Metrics | None = None


def _metrics() -> Metrics:
    global _catalogue  # noqa: PLW0603 - one catalogue per process
    if _catalogue is None:
        _catalogue = default()
    return _catalogue


# Outcomes the sender gave no HTTP status for (a transport error, or a sender that did not set it). They keep
# their own labels so they are never counted as a 2xx, 4xx or 5xx.
_CLASSIFICATIONS = {"OK": "ok", "RETRYABLE": "retryable", "REJECTED": "rejected"}


def status_class(status: str | int | None) -> str:
    """Reduce an HTTP status to 2xx, 4xx or 5xx, or a classification name to its own label. Never raises."""
    if status is None:
        return "error"
    if isinstance(status, str) and not status.isdigit():
        return _CLASSIFICATIONS.get(status, "error")
    try:
        code = int(status)
    except (TypeError, ValueError, OverflowError):
        return "error"
    return f"{code // 100}xx" if 100 <= code <= 599 else "error"


def _record(name: str, value: float, **labels: str) -> None:
    try:
        _metrics().add(name, value, **labels)
    except (ValueError, KeyError):  # a label outside the allow-list must not break a retry
        logger.warning("ingestion metric skipped", extra={"outcome": name})


class OtelIngestionObserver:
    """Implements the `Observer` protocol with metrics."""

    def _labels(self, source_system: str) -> dict[str, str]:
        return {"tenant": context.current().get("tenant_id", "unbound"), "source_family": source_system}

    def attempt(
        self,
        *,
        source_system: str,
        endpoint: str,
        status: str | None,
        latency_ms: float,
        retry_count: int,
        error_type: str | None,
    ) -> None:
        _record(
            "usep_source_attempts_total",
            1,
            status_class=status_class(status),
            **self._labels(source_system),
        )
        _record(
            "usep_source_latency_seconds",
            latency_ms / 1000,
            **self._labels(source_system),
        )

    def rate_wait(self, *, source_system: str, lane: str, seconds: float) -> None:
        _record("usep_source_rate_wait_seconds", seconds, lane=lane, **self._labels(source_system))

    def retry(self, *, source_system: str, endpoint: str, reason: str, delay_s: float) -> None:
        _record("usep_source_retries_total", 1, reason=reason, **self._labels(source_system))

    def deferred(self, *, source_system: str, endpoint: str, retry_at: datetime) -> None:
        _record("usep_source_deferred_total", 1, **self._labels(source_system))

    def dead_letter(self, *, source_system: str, endpoint: str, reason: str) -> None:
        _record("usep_source_dead_letters_total", 1, reason=reason, **self._labels(source_system))
