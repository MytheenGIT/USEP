"""Retention periods for telemetry and derived data (USEP_Observability 8; HLD 4.6, Table 9).

Values are read from configuration, not hard-coded at the call site. The variables use the prefix
`USEP_RETENTION_` (for example `USEP_RETENTION_LOGS_DAYS=90`). The defaults are the HLD and LLD values.
Audit records are not covered here: the audit trail was removed from observability.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RetentionClass(StrEnum):
    """How long a kind of data is kept."""

    TRACES = "traces"
    METRICS_AGGREGATED = "metrics_aggregated"
    LOGS = "logs"
    QUARANTINE = "quarantine"
    RAW_STAGING = "raw_staging"
    UNIT_COST = "unit_cost"
    BUS_RAW = "bus_raw"


class RetentionSettings(BaseSettings):
    """Retention periods, each one a retention class, in days."""

    model_config = SettingsConfigDict(env_prefix="USEP_RETENTION_", extra="forbid")

    traces_days: int = Field(default=30, gt=0)  # HLD Table 9: 30 days hot
    metrics_aggregated_days: int = Field(default=396, gt=0)  # 13 months
    logs_days: int = Field(default=90, gt=0)
    quarantine_days: int = Field(default=30, gt=0)
    raw_staging_days: int = Field(default=30, gt=0)  # OBS 8: raw staging bodies, 30 days (OI-87)
    unit_cost_days: int = Field(default=396, gt=0)
    bus_raw_days: int = Field(
        default=30, gt=0
    )  # LLD event bus configuration: bus.retention_days (raw topics)

    def days_for(self, retention_class: RetentionClass) -> int:
        """The period in days for one retention class."""
        return {
            RetentionClass.TRACES: self.traces_days,
            RetentionClass.METRICS_AGGREGATED: self.metrics_aggregated_days,
            RetentionClass.LOGS: self.logs_days,
            RetentionClass.QUARANTINE: self.quarantine_days,
            RetentionClass.RAW_STAGING: self.raw_staging_days,
            RetentionClass.UNIT_COST: self.unit_cost_days,
            RetentionClass.BUS_RAW: self.bus_raw_days,
        }[retention_class]


def is_expired(
    retention_class: RetentionClass,
    created_at: datetime,
    now: datetime,
    settings: RetentionSettings | None = None,
) -> bool:
    """Whether a record of `retention_class` created at `created_at` may be deleted at `now`."""
    days = (settings or RetentionSettings()).days_for(retention_class)
    return now - created_at >= timedelta(days=days)


def expired_ids(
    records: Iterable[tuple[str, RetentionClass, datetime]],
    now: datetime,
    settings: RetentionSettings,
) -> list[str]:
    """The ids of records that are past their period."""
    return [
        record_id
        for record_id, retention_class, created_at in records
        if is_expired(retention_class, created_at, now, settings)
    ]
