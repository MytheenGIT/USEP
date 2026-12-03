"""Postgres-backed storage and validation for the Settings page's scheduler choices (one row per tenant).

``ConsoleScheduler`` reads them at start-up and after every save, and runs the schedule they describe. They are
separate from ``IngestionScheduler``, which runs the sources set in ``.env`` on the static ``config.SchedulerSettings``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from db.models import SchedulerSettingsRow
from db.ports_sql import _insert

DEFAULT_CRON = "0 * * * *"  # once an hour, on the hour


def validate_cron_settings(cron: dict[str, str], connector_keys: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Checks one 5-field cron expression per connector key. Returns (valid values, field errors)."""
    values: dict[str, str] = {}
    errors: dict[str, str] = {}
    for key in connector_keys:
        raw = (cron.get(key) or "").strip()
        if not raw:
            errors[f"cron.{key}"] = "A cron expression is required"
            continue
        try:
            CronTrigger.from_crontab(raw, timezone="UTC")
        except ValueError as exc:
            errors[f"cron.{key}"] = str(exc)
            continue
        values[key] = raw
    return values, errors


def resolve_cron_settings(enabled: bool, cron: dict[str, str], connector_keys: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """What to store, and which field errors to show. Validated only when automatic updates are on: turning
    them off must always be possible, even with an unfinished or invalid expression sitting in a box, so the
    typed value is kept as given (not re-validated, not reset) and there is still something to fix if updates
    are turned on again."""
    if not enabled:
        return {key: cron.get(key, "") for key in connector_keys}, {}
    return validate_cron_settings(cron, connector_keys)


class SchedulerSettingsStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get(self, tenant_id: uuid.UUID, connector_keys: list[str]) -> tuple[bool, dict[str, str]]:
        async with self._session_factory() as session:
            row = await session.get(SchedulerSettingsRow, tenant_id)
            cron = dict(row.cron) if row else {}
            for key in connector_keys:
                cron.setdefault(key, DEFAULT_CRON)
            return (row.enabled if row else False), cron

    async def save(self, tenant_id: uuid.UUID, enabled: bool, cron: dict[str, str]) -> None:
        async with self._session_factory() as session:
            now = datetime.now(UTC)
            stmt = _insert(session, SchedulerSettingsRow).values(tenant_id=tenant_id, enabled=enabled, cron=cron, updated_at=now)
            stmt = stmt.on_conflict_do_update(
                index_elements=[SchedulerSettingsRow.tenant_id],
                set_={"cs_enabled": enabled, "cs_cron": cron, "cs_updated_at": now},
            )
            await session.execute(stmt)
            await session.commit()
