from __future__ import annotations

import datetime as dt

import pytest
from pydantic import ValidationError

from usep.observability.retention import (
    RetentionClass,
    RetentionSettings,
    audit_review_due,
    expired_ids,
)

NOW = dt.datetime(2026, 11, 30, tzinfo=dt.UTC)


def test_defaults_are_the_hld_and_lld_values() -> None:
    settings = RetentionSettings()

    assert settings.audit_retention_years == 7
    assert settings.traces_days == 30
    assert settings.logs_days == 90
    assert settings.quarantine_days == 30
    assert settings.bus_raw_days == 30


def test_an_environment_variable_changes_a_period(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USEP_RETENTION_LOGS_DAYS", "120")

    assert RetentionSettings().logs_days == 120


def test_a_pilot_audit_period_below_seven_years_is_refused() -> None:
    with pytest.raises(ValidationError, match="at least 7"):
        RetentionSettings(environment="pilot", audit_retention_years=5)


def test_the_poc_may_use_a_shorter_audit_period_as_the_recorded_deviation() -> None:
    assert RetentionSettings(environment="poc", audit_retention_years=0.5).audit_retention_years == 0.5


def test_an_unknown_setting_is_refused() -> None:
    with pytest.raises(ValidationError):
        RetentionSettings(logs_dayz=10)  # type: ignore[call-arg]


def test_the_job_returns_expired_non_audit_records_only() -> None:
    settings = RetentionSettings()
    old = NOW - dt.timedelta(days=400)
    records = [
        ("q-1", RetentionClass.QUARANTINE, NOW - dt.timedelta(days=31)),
        ("q-2", RetentionClass.QUARANTINE, NOW - dt.timedelta(days=5)),
        ("a-1", RetentionClass.AUDIT, old),
        ("l-1", RetentionClass.LOGS, old),
    ]

    assert expired_ids(records, NOW, settings) == ["q-1", "l-1"]


def test_audit_past_its_period_is_flagged_for_review_and_never_deleted() -> None:
    settings = RetentionSettings()
    ancient = NOW - dt.timedelta(days=365 * 8)

    assert audit_review_due(ancient, NOW, settings) is True
    assert expired_ids([("a-1", RetentionClass.AUDIT, ancient)], NOW, settings) == []


def test_an_unset_environment_is_held_to_the_pilot_audit_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("USEP_RETENTION_ENVIRONMENT", raising=False)
    with pytest.raises(ValidationError, match="at least 7"):
        RetentionSettings(audit_retention_years=0.5)


def test_an_infinite_audit_period_is_refused() -> None:
    with pytest.raises(ValidationError):
        RetentionSettings(environment="poc", audit_retention_years=float("inf"))
