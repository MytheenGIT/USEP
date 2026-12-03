"""Storage and validation for the Settings page's scheduler choices.

``ConsoleScheduler`` reads them at start-up and after every save, and runs the schedule they describe. They are
separate from ``IngestionScheduler``, which runs the sources set in ``.env`` on the static ``config.SchedulerSettings``.
"""

from __future__ import annotations

import uuid

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from db.connector_registry import DELTA, FULL
from db.models import ConfigurationRow, ConnectorRow, ConnectorTypeRow, ScheduleRow, ScheduleTypeRow

DEFAULT_CRON = "0 * * * *"  # once an hour, on the hour (db/connector_registry.py holds the same default for new configurations)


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
    """The schedule rows of each source's configurations: the cron expression, and DELTA_INGESTION while automatic
    updates are on, FULL_DATA_INGESTION while they are off. A source's setting applies to every configuration that
    reads it."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get(self, tenant_id: uuid.UUID, connector_keys: list[str]) -> tuple[bool, dict[str, str]]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(ScheduleRow.scheduler_configuration_id_value, ScheduleTypeRow.st_type, ConnectorTypeRow.type)
                    .join(ScheduleTypeRow, ScheduleTypeRow.id == ScheduleRow.scheduler_st_type)
                    .join(ConfigurationRow, ConfigurationRow.id == ScheduleRow.scheduler_configuration_id)
                    .join(ConnectorRow, ConnectorRow.id == ConfigurationRow.configuration_connector_id)
                    .join(ConnectorTypeRow, ConnectorTypeRow.id == ConnectorRow.connector_type_id)
                    .where(ConnectorRow.connector_tenant_id == tenant_id)
                )
            ).all()
        cron = {key: DEFAULT_CRON for key in connector_keys}
        enabled = False
        for value, st_type, type_name in rows:
            key = type_name.lower()
            if key in cron and value:
                cron[key] = value
            enabled = enabled or st_type == DELTA
        return enabled, cron

    async def save(self, tenant_id: uuid.UUID, enabled: bool, cron: dict[str, str]) -> None:
        async with self._session_factory() as session:
            st_id = await session.scalar(select(ScheduleTypeRow.id).where(ScheduleTypeRow.st_type == (DELTA if enabled else FULL)))
            for key, expression in cron.items():
                config_ids = (
                    await session.scalars(
                        select(ConfigurationRow.id)
                        .join(ConnectorRow, ConnectorRow.id == ConfigurationRow.configuration_connector_id)
                        .join(ConnectorTypeRow, ConnectorTypeRow.id == ConnectorRow.connector_type_id)
                        .where(ConnectorTypeRow.type == key.upper(), ConnectorRow.connector_tenant_id == tenant_id)
                    )
                ).all()
                if config_ids:
                    await session.execute(
                        update(ScheduleRow)
                        .where(ScheduleRow.scheduler_configuration_id.in_(config_ids))
                        .values(scheduler_configuration_id_value=expression, scheduler_st_type=st_id)
                    )
            await session.commit()
