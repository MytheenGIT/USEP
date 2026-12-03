"""SQL side of the platform's storage: the audit trail (audit_log, hash-chained per trace) and the helpers the
other stores share. Tables are described in db/models.py and db/init/001_schema.sql.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from db.models import AuditLogRow, TenantRow
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from usep.core.ids import new_id
from usep.ingestion.ports.audit import AuditEvent

SessionFactory = async_sessionmaker[AsyncSession]


def insert_for(session: AsyncSession, model: type) -> Any:
    """An INSERT that supports ON CONFLICT, for the database this session is on."""
    return {"postgresql": pg_insert, "sqlite": sqlite_insert}[session.get_bind().dialect.name](model)


def _utc(value: datetime | None) -> datetime | None:
    # SQLite hands back naive datetimes; Postgres hands back aware ones.
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _trace_filter(trace_id: UUID | None) -> Any:
    return AuditLogRow.trace_id.is_(None) if trace_id is None else AuditLogRow.trace_id == trace_id


def _chain_digest(prev: str | None, body: dict[str, Any]) -> str:
    return hashlib.sha256(((prev or "") + _canonical(body)).encode()).hexdigest()


def _body(tenant_id: UUID, trace_id: UUID | None, at: datetime, version: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "tenant_id": str(tenant_id), "trace_id": str(trace_id) if trace_id else None, "at": at.isoformat(),
        "version": version, **payload,
    }


class SqlAuditWriter:
    """``AuditPort`` into ``audit_log``: append-only (a trigger refuses UPDATE and DELETE) and hash-chained within one
    trace. A trace is one connector activity (``trace_id`` = its ``connector_activity.id``); the console's own events
    have none. ``details`` holds the source, action, status and the event's details as canonical JSON."""

    def __init__(self, session_factory: SessionFactory, tenant_id: UUID, trace_id: UUID | None, app_version: str) -> None:
        self._sf = session_factory
        self._tenant_id = tenant_id
        self._trace_id = trace_id
        self._app_version = app_version
        self._lock = asyncio.Lock()

    async def record(self, event: AuditEvent) -> None:
        payload = {
            "source": event.source, "action": event.action, "status": event.status,
            "details": json.loads(_canonical(event.details)),
        }
        body = _body(self._tenant_id, self._trace_id, event.at, self._app_version, payload)
        async with self._lock, self._sf() as session:
            # One writer at a time across processes: a second writer waits on the tenant row, then reads the hash the first wrote.
            await session.execute(select(TenantRow.id).where(TenantRow.id == self._tenant_id).with_for_update())
            prev = await session.scalar(
                select(AuditLogRow.hash)
                .where(AuditLogRow.tenant_id == self._tenant_id, _trace_filter(self._trace_id))
                .order_by(AuditLogRow.created_at.desc(), AuditLogRow.id.desc())
                .limit(1)
            )
            session.add(
                AuditLogRow(
                    id=new_id(), tenant_id=self._tenant_id, trace_id=self._trace_id, created_at=event.at,
                    details=_canonical(payload), version=self._app_version, prev_hash=prev,
                    hash=_chain_digest(prev, body),
                )
            )
            await session.commit()


async def verify_audit_chain(session_factory: SessionFactory, tenant_id: UUID, trace_id: UUID | None) -> bool:
    """True if every event of the trace still hashes to what is stored and links to the one before it."""
    async with session_factory() as session:
        rows = list(
            (
                await session.scalars(
                    select(AuditLogRow)
                    .where(AuditLogRow.tenant_id == tenant_id, _trace_filter(trace_id))
                    .order_by(AuditLogRow.created_at, AuditLogRow.id)
                )
            ).all()
        )
    prev: str | None = None
    for row in rows:
        body = _body(row.tenant_id, row.trace_id, _utc(row.created_at), row.version, json.loads(row.details or "null"))
        if row.prev_hash != prev or row.hash != _chain_digest(prev, body):
            return False
        prev = row.hash
    return True


class ActivityCursorStore:
    """The sync's resume positions for one run, keyed by ``<source>:<scope>:<lane>`` (the cursor manager's keys).
    Loaded from the connector's last PASSED run when a DELTA run starts, and written back to that run's
    ``connector_activity_cursor`` when it finishes. A FULL run starts with none and reads everything."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._cursors: dict[str, str] = dict(initial or {})

    async def get_cursor(self, source: str) -> str | None:
        return self._cursors.get(source)

    async def set_cursor(self, source: str, cursor: str) -> None:
        self._cursors[source] = cursor

    def snapshot(self) -> dict[str, str]:
        return dict(self._cursors)


class ConfigScopedCursorStore:
    """Prefixes every cursor key with a configuration id, so two configurations -- or two
    generations of the same one, "Edit and resubmit" included -- never share a cursor even
    when they read the same scope (the same Jira project, the same GitHub repository)."""

    def __init__(self, inner: Any, config_id: str) -> None:
        self._inner = inner
        self._prefix = f"{config_id}:"

    async def get_cursor(self, source: str) -> str | None:
        return await self._inner.get_cursor(self._prefix + source)

    async def set_cursor(self, source: str, cursor: str) -> None:
        await self._inner.set_cursor(self._prefix + source, cursor)
