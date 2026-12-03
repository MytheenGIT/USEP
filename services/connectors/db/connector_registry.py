"""The console's connectors, configurations and runs in the platform's tables (db/models.py, db/init/001_schema.sql).

A configuration in the UI becomes one ``connector`` row per source it reads, and one ``configuration`` row per connector
and configuration. The configuration row's value is the configuration itself as JSON (name, status, the non-secret
settings of the connector, when it was read). The connector row holds the connector's identity and its token, encrypted.
A ``schedule`` row holds the cron expression and whether automatic updates are on. Every sync is a
``connector_activity`` row (its sync type, cursor, content hash, size, status); each normalize run is a ``normalization``
row whose files live in S3 under normalized_data/.

Locks: a Postgres advisory lock serializes the lookups that create a row, so two first runs of one connector cannot both
create it (see ``_lock``). On SQLite, which the tests use, the lock is a no-op.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from db.models import (
    AuditLogRow,
    ConfigTypeRow,
    ConfigurationRow,
    ConnectorActivityRow,
    ConnectorRow,
    ConnectorTypeRow,
    NormalizationRow,
    ScheduleRow,
    ScheduleTypeRow,
    StatusRow,
    UserRow,
)
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from usep.core.ids import new_id

FULL = "FULL_DATA_INGESTION"
DELTA = "DELTA_INGESTION"
DEFAULT_CRON = "0 * * * *"  # once an hour, on the hour


@dataclass(frozen=True, slots=True)
class RunStart:
    activity_id: UUID | None
    sync_type: str | None
    initial_cursor: dict[str, Any]
    previous_hash: str | None


@dataclass(frozen=True, slots=True)
class ConfigConnector:
    connector_row_id: UUID
    source: str  # the connector type in lower case: jira, confluence, ...
    encrypted_token: str | None


async def _lock(session, key: str) -> None:
    """Holds a Postgres advisory lock for ``key`` until the session commits. Two runs that look up the same row at the
    same moment queue here, so the second one finds the row the first one created. A no-op on SQLite."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


def _utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _payload(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class ConnectorRegistry:
    def __init__(self, session_factory: async_sessionmaker, tenant_id: UUID, enabled: bool = True) -> None:
        self._sf = session_factory
        self._tenant_id = tenant_id
        self.enabled = enabled

    async def get_or_create_user(self, tenant_id: UUID, username: str) -> UUID | None:
        """The account the console signs in with: the one row in ``users`` whose email is the admin's username."""
        if not self.enabled or not username:
            return None
        async with self._sf() as session:
            return await session.scalar(select(UserRow.id).where(UserRow.user_email == username))

    async def user_password_hash(self, username: str) -> str | None:
        async with self._sf() as session:
            return await session.scalar(
                select(UserRow.user_password).where(UserRow.user_email == username, UserRow.user_tenant_id == self._tenant_id)
            )

    async def get_or_create_connector(
        self,
        *,
        tenant_id: UUID,
        connector_type: str,
        url: str | None,
        project_id: str | None,
        query: str | None,
        user_email: str | None,
        repo_list: list[str],
        encrypted_password: str | None,
    ) -> UUID | None:
        """The ``connector`` row for this source and target, updated in place with the current token and query."""
        if not self.enabled:
            return None
        async with self._sf() as session:
            await _lock(session, f"connector:{tenant_id}:{connector_type.upper()}:{url or ''}:{project_id or ''}:{user_email or ''}")
            type_id = await session.scalar(select(ConnectorTypeRow.id).where(ConnectorTypeRow.type == connector_type.upper()))
            if type_id is None:
                raise ValueError(f"unknown connector_type {connector_type!r} -- is db-init up to date?")
            rows = (
                await session.scalars(
                    select(ConnectorRow).where(ConnectorRow.connector_type_id == type_id, ConnectorRow.connector_tenant_id == tenant_id)
                )
            ).all()
            row = next(
                (r for r in rows if (r.connector_url or "") == (url or "") and (r.connector_project_id or "") == (project_id or "")
                 and (r.connector_user_email or "") == (user_email or "")),
                None,
            )
            if row is None:
                row = ConnectorRow(
                    id=new_id(), connector_status_name="IN_PROGRESS", connector_type_id=type_id, connector_url=url,
                    connector_project_id=project_id, connector_user_email=user_email, connector_tenant_id=tenant_id,
                )
                session.add(row)
            if encrypted_password is not None:
                row.connector_password = encrypted_password
            row.connector_query = query
            row.connector_repo_list = list(repo_list)
            await session.commit()
            return row.id

    async def record_configuration(self, connector_row_id: UUID | None, user_row_id: UUID | None, settings: dict) -> UUID | None:
        """The ``configuration`` row of this connector for this configuration (``settings["id"]``), holding the whole
        configuration as JSON. Created with its default schedule the first time."""
        if not self.enabled or connector_row_id is None or user_row_id is None:
            return None
        value = json.dumps(settings, sort_keys=True)
        async with self._sf() as session:
            await _lock(session, f"configuration:{connector_row_id}:{settings.get('id')}")
            rows = (
                await session.scalars(select(ConfigurationRow).where(ConfigurationRow.configuration_connector_id == connector_row_id))
            ).all()
            row = next((r for r in rows if _payload(r.configuration_config_type_field_value).get("id") == settings.get("id")), None)
            if row is None:
                config_type = await session.scalar(select(ConfigTypeRow.id).where(ConfigTypeRow.config_type == "INGESTION"))
                row = ConfigurationRow(
                    id=new_id(), configuration_connector_id=connector_row_id, configuration_user_id=user_row_id,
                    configuration_config_type_field=config_type,
                )
                session.add(row)
                await session.flush()
                full = await session.scalar(select(ScheduleTypeRow.id).where(ScheduleTypeRow.st_type == FULL))
                session.add(ScheduleRow(id=new_id(), scheduler_configuration_id=row.id,
                                        scheduler_configuration_id_value=DEFAULT_CRON, scheduler_st_type=full))
            row.configuration_user_id = user_row_id
            row.configuration_config_type_field_value = value
            await session.commit()
            return row.id

    async def configuration_payloads(self) -> list[dict[str, Any]]:
        """Every configuration of the tenant, as its JSON (one per configuration id)."""
        async with self._sf() as session:
            values = (
                await session.scalars(
                    select(ConfigurationRow.configuration_config_type_field_value)
                    .join(ConnectorRow, ConnectorRow.id == ConfigurationRow.configuration_connector_id)
                    .where(ConnectorRow.connector_tenant_id == self._tenant_id)
                )
            ).all()
        by_id: dict[str, dict[str, Any]] = {}
        for value in values:
            payload = _payload(value)
            if payload.get("id"):
                by_id[payload["id"]] = payload
        return list(by_id.values())

    async def set_configuration_payload(self, config_id: str, payload: dict[str, Any]) -> None:
        """Replaces the JSON of every row of this configuration (its status, its times, its sources)."""
        value = json.dumps(payload, sort_keys=True)
        async with self._sf() as session:
            rows = (
                await session.scalars(
                    select(ConfigurationRow)
                    .join(ConnectorRow, ConnectorRow.id == ConfigurationRow.configuration_connector_id)
                    .where(ConnectorRow.connector_tenant_id == self._tenant_id)
                )
            ).all()
            for row in rows:
                if _payload(row.configuration_config_type_field_value).get("id") == config_id:
                    row.configuration_config_type_field_value = value
            await session.commit()

    async def configuration_connectors(self, config_id: str) -> dict[str, ConfigConnector]:
        """Each connector of this configuration: its row, its type and its encrypted token."""
        async with self._sf() as session:
            rows = (
                await session.execute(
                    select(ConfigurationRow.configuration_config_type_field_value, ConnectorRow.id,
                           ConnectorRow.connector_password, ConnectorTypeRow.type)
                    .join(ConnectorRow, ConnectorRow.id == ConfigurationRow.configuration_connector_id)
                    .join(ConnectorTypeRow, ConnectorTypeRow.id == ConnectorRow.connector_type_id)
                    .where(ConnectorRow.connector_tenant_id == self._tenant_id)
                )
            ).all()
        found: dict[str, ConfigConnector] = {}
        for value, connector_id, token, type_name in rows:
            if _payload(value).get("id") == config_id:
                found[type_name.lower()] = ConfigConnector(connector_id, type_name.lower(), token)
        return found

    async def passed_normalizations(self, connector_row_id: UUID) -> list[tuple[UUID, datetime | None]]:
        """The normalize runs of a connector that passed, oldest first. A delta run's files cover only what changed,
        so the graph reads all of them, and the newest copy of each object wins."""
        async with self._sf() as session:
            rows = (
                await session.scalars(
                    select(NormalizationRow.id, NormalizationRow.normalize_startdate)
                    .join(ConnectorActivityRow, ConnectorActivityRow.id == NormalizationRow.normalize_connector_activity_id)
                    .where(ConnectorActivityRow.connector_id == connector_row_id, NormalizationRow.normalize_status_name == "PASSED")
                    .order_by(NormalizationRow.normalize_startdate.asc(), NormalizationRow.id.asc())
                )
            ).all()
        return [(row[0], _utc(row[1])) for row in rows]

    async def set_schedule(self, configuration_row_id: UUID | None, cron: str | None, automatic: bool) -> None:
        """The schedule row for a configuration: its cron expression, and DELTA when automatic updates are on, FULL when off."""
        if not self.enabled or configuration_row_id is None:
            return None
        async with self._sf() as session:
            await _lock(session, f"schedule:{configuration_row_id}")
            st = await session.scalar(select(ScheduleTypeRow.id).where(ScheduleTypeRow.st_type == (DELTA if automatic else FULL)))
            row = await session.scalar(select(ScheduleRow).where(ScheduleRow.scheduler_configuration_id == configuration_row_id))
            if row is None:
                row = ScheduleRow(id=new_id(), scheduler_configuration_id=configuration_row_id, scheduler_st_type=st)
                session.add(row)
            row.scheduler_configuration_id_value = cron
            row.scheduler_st_type = st
            await session.commit()

    async def start_activity(self, connector_row_id: UUID | None, activity_id: UUID) -> RunStart:
        """A new run for this connector, under the id the caller also uses for its files and audit trace. Its cursor,
        sync type and previous hash come from the connector's last PASSED run: none means a FULL run that reads
        everything, otherwise a DELTA run that resumes from that run's cursor."""
        if not self.enabled or connector_row_id is None:
            return RunStart(None, None, {}, None)
        async with self._sf() as session:
            previous = await session.scalar(
                select(ConnectorActivityRow)
                .where(ConnectorActivityRow.connector_id == connector_row_id, ConnectorActivityRow.connector_activity_status_name == "PASSED")
                .order_by(ConnectorActivityRow.connector_activity_start_time.desc())
                .limit(1)
            )
            sync = DELTA if previous is not None else FULL
            sync_type_id = await session.scalar(select(ScheduleTypeRow.id).where(ScheduleTypeRow.st_type == sync))
            in_progress = await session.scalar(select(StatusRow.type).where(StatusRow.type == "IN_PROGRESS"))
            row = ConnectorActivityRow(
                id=activity_id, connector_id=connector_row_id, connector_activity_start_time=datetime.now(UTC),
                connector_activity_executed_start_time=datetime.now(UTC), connector_activity_sync_type_id=sync_type_id,
                connector_activity_status_name=in_progress, connector_activity_has_error=False,
            )
            session.add(row)
            await session.commit()
            initial = dict(previous.connector_activity_cursor or {}) if previous is not None else {}
            return RunStart(row.id, sync, initial, previous.connector_activity_hash_key if previous is not None else None)

    async def finish_activity(
        self,
        activity_id: UUID | None,
        *,
        status: str,
        message: str | None,
        size: int,
        hash_key: str | None,
        cursor: dict[str, Any],
        has_error: bool,
    ) -> None:
        if not self.enabled or activity_id is None:
            return None
        now = datetime.now(UTC)
        async with self._sf() as session:
            row = await session.get(ConnectorActivityRow, activity_id)
            if row is None:
                raise ValueError(f"no connector_activity row {activity_id}")
            row.connector_activity_status_name = status
            row.connector_activity_message = message
            row.connector_activity_size = size
            row.connector_activity_hash_key = hash_key
            row.connector_activity_cursor = cursor
            row.connector_activity_has_error = has_error
            row.connector_activity_endtime = now
            row.connector_activity_executed_end_time = now
            connector = await session.get(ConnectorRow, row.connector_id)
            if connector is not None:
                connector.connector_status_name = status
            await session.commit()

    async def start_normalize(self, activity_id: UUID | None) -> UUID | None:
        if not self.enabled or activity_id is None:
            return None
        async with self._sf() as session:
            row = NormalizationRow(
                id=new_id(), normalize_connector_activity_id=activity_id,
                normalize_status_name="IN_PROGRESS", normalize_startdate=datetime.now(UTC),
            )
            session.add(row)
            await session.commit()
            return row.id

    async def finish_normalize(
        self, normalization_id: UUID | None, *, status: str, details: str | None, size: int, hash_key: str | None
    ) -> None:
        if not self.enabled or normalization_id is None:
            return None
        async with self._sf() as session:
            row = await session.get(NormalizationRow, normalization_id)
            if row is None:
                raise ValueError(f"no normalization row {normalization_id}")
            row.normalize_status_name = status
            row.normalize_details = details
            row.normalize_size = size
            row.normalize_hashkey = hash_key
            row.normalize_enddate = datetime.now(UTC)
            await session.commit()

    async def list_connectors(self, tenant_id: UUID) -> list[dict]:
        async with self._sf() as session:
            rows = (await session.scalars(select(ConnectorRow).where(ConnectorRow.connector_tenant_id == tenant_id))).all()
            return [
                {"id": str(r.id), "type_id": str(r.connector_type_id), "status": r.connector_status_name, "url": r.connector_url,
                 "project_id": r.connector_project_id, "user_email": r.connector_user_email, "repo_list": r.connector_repo_list}
                for r in rows
            ]

    async def list_activities(self, tenant_id: UUID, limit: int = 50) -> list[dict]:
        async with self._sf() as session:
            rows = (
                await session.scalars(
                    select(ConnectorActivityRow)
                    .join(ConnectorRow, ConnectorRow.id == ConnectorActivityRow.connector_id)
                    .where(ConnectorRow.connector_tenant_id == tenant_id)
                    .order_by(ConnectorActivityRow.connector_activity_start_time.desc())
                    .limit(limit)
                )
            ).all()
            return [
                {"id": str(r.id), "connector_id": str(r.connector_id), "status": r.connector_activity_status_name,
                 "started_at": _iso(r.connector_activity_start_time), "ended_at": _iso(r.connector_activity_endtime),
                 "size": r.connector_activity_size, "hash_key": r.connector_activity_hash_key, "message": r.connector_activity_message}
                for r in rows
            ]

    async def list_audit(self, tenant_id: UUID, limit: int = 50) -> list[dict]:
        async with self._sf() as session:
            rows = (
                await session.scalars(
                    select(AuditLogRow).where(AuditLogRow.tenant_id == tenant_id).order_by(AuditLogRow.created_at.desc()).limit(limit)
                )
            ).all()
            out: list[dict[str, Any]] = []
            for r in rows:
                payload = _payload(r.details)
                out.append({"id": str(r.id), "at": _iso(r.created_at), "trace_id": str(r.trace_id) if r.trace_id else None,
                            "source": payload.get("source"), "action": payload.get("action"), "status": payload.get("status"),
                            "details": payload.get("details")})
            return out
