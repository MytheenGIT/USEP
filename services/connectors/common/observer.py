"""``Observer`` that writes every outbound call, wait, retry and dead letter as a structured log
line (spec 7.2: external calls record endpoint, status, latency and retry count). OpenTelemetry
export is a later step; the logs go to the same place the rest of the service logs to.
"""

from __future__ import annotations

import re
from datetime import datetime
from uuid import UUID

import structlog

from usep.observability.metrics import Metrics

logger = structlog.get_logger("usep.source_call")


class StructlogObserver:
    def attempt(
        self, *, source_system: str, endpoint: str, status: str | None, latency_ms: float, retry_count: int,
        error_type: str | None,
    ) -> None:
        logger.info(
            "source_call", source=source_system, endpoint=endpoint, status=status,
            latency_ms=round(latency_ms, 1), retry_count=retry_count, error_type=error_type,
        )

    def rate_wait(self, *, source_system: str, lane: str, seconds: float) -> None:
        logger.info("source_rate_wait", source=source_system, lane=lane, seconds=round(seconds, 3))

    def retry(self, *, source_system: str, endpoint: str, reason: str, delay_s: float) -> None:
        logger.warning("source_retry", source=source_system, endpoint=endpoint, reason=reason, delay_s=round(delay_s, 3))

    def deferred(self, *, source_system: str, endpoint: str, retry_at: datetime) -> None:
        logger.warning("source_deferred", source=source_system, endpoint=endpoint, retry_at=retry_at.isoformat())

    def dead_letter(self, *, source_system: str, endpoint: str, reason: str) -> None:
        logger.error("source_dead_letter", source=source_system, endpoint=endpoint, reason=reason)


_TOKEN = re.compile(r"[^A-Za-z0-9_.-]+")


def _token(value: object) -> str:
    return _TOKEN.sub("_", str(value))[:64] or "none"


def _status_class(status: str | None) -> str:
    return f"{status[0]}xx" if status and status[0].isdigit() else "none"


class MetricsObserver:
    """Counts and times every source call in the metric catalogue, then passes the call on to the structured log.
    A metric that cannot be written is logged and dropped: telemetry never fails a source call."""

    def __init__(self, metrics: Metrics, tenant_id: UUID, inner: StructlogObserver) -> None:
        self._metrics = metrics
        self._tenant = str(tenant_id)
        self._inner = inner

    def _add(self, name: str, value: float, **labels: str) -> None:
        try:
            self._metrics.add(name, value, tenant=self._tenant, **labels)
        except Exception as exc:  # noqa: BLE001 -- telemetry never fails a source call
            logger.warning("telemetry.metric_failed", metric=name, error=type(exc).__name__)

    def attempt(
        self, *, source_system: str, endpoint: str, status: str | None, latency_ms: float, retry_count: int,
        error_type: str | None,
    ) -> None:
        self._inner.attempt(
            source_system=source_system, endpoint=endpoint, status=status, latency_ms=latency_ms,
            retry_count=retry_count, error_type=error_type,
        )
        self._add("usep_source_attempts_total", 1, source_family=source_system, status_class=_status_class(status))
        self._add("usep_source_latency_seconds", latency_ms / 1000, source_family=source_system)

    def rate_wait(self, *, source_system: str, lane: str, seconds: float) -> None:
        self._inner.rate_wait(source_system=source_system, lane=lane, seconds=seconds)
        self._add("usep_source_rate_wait_seconds", seconds, source_family=source_system, lane=_token(lane))

    def retry(self, *, source_system: str, endpoint: str, reason: str, delay_s: float) -> None:
        self._inner.retry(source_system=source_system, endpoint=endpoint, reason=reason, delay_s=delay_s)
        self._add("usep_source_retries_total", 1, source_family=source_system, reason=_token(reason))

    def deferred(self, *, source_system: str, endpoint: str, retry_at: datetime) -> None:
        self._inner.deferred(source_system=source_system, endpoint=endpoint, retry_at=retry_at)
        self._add("usep_source_deferred_total", 1, source_family=source_system)

    def dead_letter(self, *, source_system: str, endpoint: str, reason: str) -> None:
        self._inner.dead_letter(source_system=source_system, endpoint=endpoint, reason=reason)
        self._add("usep_source_dead_letters_total", 1, source_family=source_system, reason=_token(reason))
