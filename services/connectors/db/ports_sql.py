"""SQL implementations of the foundation's ``CursorStorePort`` and ``QuarantinePort``. The tenant is bound at construction, as the ports document.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from db.models import AuditLogRow, CursorRow, QuarantineRow, RunSnapshotRow
from db.trace_types import trace_type_for
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from usep.core.ids import new_id
from usep.ingestion.domain.events import QuarantineRecord
from usep.ingestion.ports.audit import AuditEvent
from usep.ingestion.ports.cursor_store import CursorStorePort

SessionFactory = async_sessionmaker[AsyncSession]


def _insert(session: AsyncSession, model: type) -> Any:
    """An INSERT that supports ON CONFLICT, for the database this session is on."""
    return {"postgresql": pg_insert, "sqlite": sqlite_insert}[session.get_bind().dialect.name](model)


def _utc(value: datetime | None) -> datetime | None:
    # SQLite hands back naive datetimes; Postgres hands back aware ones.
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


class SqlCursorStore:
    def __init__(self, session_factory: SessionFactory, tenant_id: UUID) -> None:
        self._sf = session_factory
        self._tenant_id = tenant_id

    async def get_cursor(self, source: str) -> str | None:
        async with self._sf() as session:
            row = await session.get(CursorRow, (self._tenant_id, source))
            return row.cursor if row else None

    async def set_cursor(self, source: str, cursor: str) -> None:
        now = datetime.now(UTC)
        async with self._sf() as session:
            await session.execute(
                _insert(session, CursorRow)
                .values(tenant_id=self._tenant_id, key=source, cursor=cursor, updated_at=now)
                .on_conflict_do_update(
                    index_elements=[CursorRow.tenant_id, CursorRow.key], set_={"sc_cursor": cursor, "sc_updated_at": now}
                )
            )
            await session.commit()


class ConfigScopedCursorStore:
    """Prefixes every cursor key with a configuration id, so two configurations -- or two
    generations of the same one, "Edit and resubmit" included -- never share a cursor even
    when they read the same scope (the same Jira project, the same GitHub repository)."""

    def __init__(self, inner: CursorStorePort, config_id: str, *, full_read: bool = False) -> None:
        self._inner = inner
        self._prefix = f"{config_id}:"
        self._full_read = full_read  # an edited connector is read in full: no cursor to start from

    async def get_cursor(self, source: str) -> str | None:
        if self._full_read:
            return None
        return await self._inner.get_cursor(self._prefix + source)

    async def set_cursor(self, source: str, cursor: str) -> None:
        await self._inner.set_cursor(self._prefix + source, cursor)


class SqlQuarantine:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._sf = session_factory

    async def quarantine(
        self, tenant_id: UUID, source: str, scope_id: str, object_type: str, object_id: str,
        record: QuarantineRecord,
    ) -> UUID:
        row_id = new_id()
        async with self._sf() as session:
            session.add(
                QuarantineRow(
                    id=row_id, tenant_id=tenant_id, source=source, scope_id=scope_id, object_type=object_type,
                    object_id=object_id, reason_code=record.reason_code,
                    detector_counts=dict(record.detector_counts), created_at=datetime.now(UTC),
                )
            )
            await session.commit()
        return row_id


def audit_hash(prev: str | None, body: dict) -> str:
    """One link of the audit chain: SHA-256 of the previous row's hash followed by this row's canonical JSON."""
    return hashlib.sha256(((prev or "") + _canonical(body)).encode()).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


class SqlAuditWriter:
    """``AuditPort`` into the append-only ``audit_log`` table, hash-chained within one trace.

    Bind one instance to a run (``trace_id=connector_activity_id``) so every event of that run is chained in order.
    """

    def __init__(
        self, session_factory: SessionFactory, tenant_id: UUID, trace_id: UUID | None, app_version: str
    ) -> None:
        self._sf = session_factory
        self._tenant_id = tenant_id
        self._trace_id = trace_id
        self._app_version = app_version
        self._lock = asyncio.Lock()
        self._last_hash: str | None = None
        self._loaded = False

    async def _previous_hash(self, session: AsyncSession) -> str | None:
        if not self._loaded:
            query = select(AuditLogRow.hash).where(AuditLogRow.tenant_id == self._tenant_id)
            query = query.where(
                AuditLogRow.trace_id == self._trace_id if self._trace_id else AuditLogRow.trace_id.is_(None)
            )
            self._last_hash = await session.scalar(query.order_by(AuditLogRow.id.desc()).limit(1))
            self._loaded = True
        return self._last_hash

    async def record(self, event: AuditEvent) -> None:
        details = json.loads(_canonical(event.details))  # anything that is not plain JSON becomes its string form
        row_id = new_id()
        async with self._lock, self._sf() as session:
            prev = await self._previous_hash(session)
            body = {
                "id": str(row_id), "tenant_id": str(self._tenant_id),
                "trace_id": str(self._trace_id) if self._trace_id else None, "at": event.at.isoformat(),
                "source": event.source, "action": event.action, "status": event.status, "details": details,
                "app_version": self._app_version,
            }
            digest = audit_hash(prev, body)
            trace_name = trace_type_for(event.action)
            trace_type_id = None
            # The trace_type table is seeded on Postgres; the SQLite test schema has no such table, so there it stays empty.
            if trace_name is not None and session.get_bind().dialect.name == "postgresql":
                trace_type_id = (await session.execute(text("SELECT tt_id FROM trace_type WHERE tt_type = :t"), {"t": trace_name})).scalar()
            session.add(
                AuditLogRow(
                    id=row_id, tenant_id=self._tenant_id, trace_id=self._trace_id, created_at=event.at, source=event.source,
                    action=event.action, status=event.status, details=details, app_version=self._app_version,
                    prev_hash=prev, hash=digest, trace_type_id=trace_type_id,
                )
            )
            await session.commit()
            self._last_hash = digest


async def verify_audit_chain(session_factory: SessionFactory, tenant_id: UUID, trace_id: UUID | None) -> bool:
    """True if every event of the trace still hashes to what is stored and links to the one before it."""
    async with session_factory() as session:
        query = select(AuditLogRow).where(AuditLogRow.tenant_id == tenant_id)
        query = query.where(AuditLogRow.trace_id == trace_id if trace_id else AuditLogRow.trace_id.is_(None))
        rows = list((await session.scalars(query.order_by(AuditLogRow.id))).all())
    prev: str | None = None
    for row in rows:
        body = {
            "id": str(row.id), "tenant_id": str(row.tenant_id), "trace_id": str(row.trace_id) if row.trace_id else None,
            "at": (_utc(row.created_at) or row.created_at).isoformat(), "source": row.source, "action": row.action,
            "status": row.status, "details": row.details, "app_version": row.app_version,
        }
        if row.prev_hash != prev or row.hash != audit_hash(prev, body):
            return False
        prev = row.hash
    return True


_SECRET_WORDS = ("token", "secret", "password", "email")


def _without_secrets(config: dict[str, Any]) -> dict[str, Any]:
    return {
        k: _without_secrets(v) if isinstance(v, dict) else v
        for k, v in config.items()
        if not any(word in k.lower() for word in _SECRET_WORDS)
    }


class SqlRunSnapshots:
    def __init__(self, session_factory: SessionFactory, tenant_id: UUID) -> None:
        self._sf = session_factory
        self._tenant_id = tenant_id

    async def record(self, connector_activity_id: UUID, source: str, config: dict[str, Any]) -> None:
        safe = json.loads(_canonical(_without_secrets(config)))
        async with self._sf() as session:
            session.add(
                RunSnapshotRow(
                    connector_activity_id=connector_activity_id, tenant_id=self._tenant_id, source=source, taken_at=datetime.now(UTC),
                    config=safe, config_hash=hashlib.sha256(_canonical(safe).encode()).hexdigest(),
                )
            )
            await session.commit()
