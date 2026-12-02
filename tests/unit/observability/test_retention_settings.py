from __future__ import annotations

import datetime as dt

import pytest
from pydantic import ValidationError

from usep.observability.retention import RetentionClass, RetentionSettings, expired_ids

NOW = dt.datetime(2026, 11, 30, tzinfo=dt.UTC)


def test_defaults_are_the_hld_and_lld_values() -> None:
    settings = RetentionSettings()

    assert settings.traces_days == 30
    assert settings.logs_days == 90
    assert settings.quarantine_days == 30
    assert settings.metrics_aggregated_days == 396
    assert settings.bus_raw_days == 30


def test_an_environment_variable_changes_a_period(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USEP_RETENTION_LOGS_DAYS", "120")

    assert RetentionSettings().logs_days == 120


def test_an_unknown_setting_is_refused() -> None:
    with pytest.raises(ValidationError):
        RetentionSettings(logs_dayz=10)  # type: ignore[call-arg]


def test_the_job_returns_expired_records_only() -> None:
    settings = RetentionSettings()
    old = NOW - dt.timedelta(days=400)
    records = [
        ("q-1", RetentionClass.QUARANTINE, NOW - dt.timedelta(days=31)),
        ("q-2", RetentionClass.QUARANTINE, NOW - dt.timedelta(days=5)),
        ("l-1", RetentionClass.LOGS, old),
    ]

    assert expired_ids(records, NOW, settings) == ["q-1", "l-1"]
