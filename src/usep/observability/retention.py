"""Retention classes, their settings, and the job that applies them (USEP_Observability 8; HLD 4.6, Table 9).

Values are read from configuration, not hard-coded at the call site. The variables use the prefix
`USEP_RETENTION_` (for example `USEP_RETENTION_LOGS_DAYS=90`). The defaults are the HLD and LLD values.

The job never deletes audit records. Audit is kept in WORM storage for `audit_retention_years`, and a
record past that age is reported for review, not removed. In pilot and prod the audit period cannot be
shorter than seven years (LLD 2.8, `audit.retention_years`). The PoC may use a shorter period as the
recorded D14 deviation, which needs an exit date before the pilot.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PILOT_MIN_AUDIT_YEARS = 7


class RetentionClass(StrEnum):
    """How long a kind of data is kept."""

    AUDIT = "audit"
    TRACES = "traces"
    METRICS_AGGREGATED = "metrics_aggregated"
    LOGS = "logs"
    QUARANTINE = "quarantine"
    RAW_STAGING = "raw_staging"
    UNIT_COST = "unit_cost"
    BUS_RAW = "bus_raw"


class RetentionSettings(BaseSettings):
    """Retention periods. Each field is one retention class, in days, except the audit period in years."""

    model_config = SettingsConfigDict(env_prefix="USEP_RETENTION_", extra="forbid")

    # Not defaulted to "poc": an unset environment is held to the pilot floor (fail closed).
    environment: Literal["poc", "pilot", "prod"] | None = None
    audit_retention_years: float = Field(
        default=7, gt=0, allow_inf_nan=False
    )  # LLD 2.8: audit.retention_years
    traces_days: int = Field(default=30, gt=0)  # HLD Table 9: 30 days hot
    metrics_aggregated_days: int = Field(default=396, gt=0)  # 13 months
    logs_days: int = Field(default=90, gt=0)
    quarantine_days: int = Field(default=30, gt=0)
    raw_staging_days: int = Field(default=30, gt=0)  # OBS 8: raw staging bodies, 30 days (OI-87)
    unit_cost_days: int = Field(default=396, gt=0)
    bus_raw_days: int = Field(
        default=30, gt=0
    )  # LLD event bus configuration: bus.retention_days (raw topics)

    @model_validator(mode="after")
    def _audit_meets_the_pilot_floor(self) -> RetentionSettings:
        if self.environment != "poc" and self.audit_retention_years < PILOT_MIN_AUDIT_YEARS:
            raise ValueError(
                f"audit_retention_years must be at least {PILOT_MIN_AUDIT_YEARS} outside the PoC (D14)"
            )
        return self

    def days_for(self, retention_class: RetentionClass) -> int | None:
        """The period in days, or None for audit (never deleted by the job)."""
        if retention_class is RetentionClass.AUDIT:
            return None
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
    if days is None:
        return False
    return now - created_at >= timedelta(days=days)


def audit_review_due(created_at: datetime, now: datetime, settings: RetentionSettings) -> bool:
    """Whether an audit record has reached its configured period, so governance must review it.

    This never causes a deletion. Deletion needs legal hold to be absent and the governance process.
    """
    return now - created_at >= timedelta(days=settings.audit_retention_years * 365)


def expired_ids(
    records: Iterable[tuple[str, RetentionClass, datetime]],
    now: datetime,
    settings: RetentionSettings,
) -> list[str]:
    """The ids of non-audit records that are past their period. Audit ids are never returned."""
    return [
        record_id
        for record_id, retention_class, created_at in records
        if retention_class is not RetentionClass.AUDIT
        and is_expired(retention_class, created_at, now, settings)
    ]
