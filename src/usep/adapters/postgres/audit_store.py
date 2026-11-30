"""`AuditStorePort` over the `audit_record` table (migrations/0001_audit_record.sql).

The table is append-only at the database level: the trigger refuses UPDATE and DELETE, so the chain
cannot be rewritten through this adapter or any other client. A duplicate `chain_seq` for a tenant
raises `ValueError`, which the writer turns into a refused write (fail closed).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from usep.observability.audit import ChainRecord

_COLUMNS = (
    "audit_id, tenant_id, chain_seq, at, actor, component, action, phase, status, version, "
    "run_id, trace_id, evidence_ref, details, prev_hash, record_hash"
)


def _row_to_record(row: tuple[Any, ...]) -> ChainRecord:
    (audit_id, tenant_id, chain_seq, at, actor, component, action, phase, status, version,
     run_id, trace_id, evidence_ref, details, prev_hash, record_hash) = row  # fmt: skip
    return ChainRecord(
        audit_id=audit_id,
        tenant_id=tenant_id,
        at=at,
        actor=actor,
        component=component,
        action=action,
        phase=phase,
        status=status,
        version=version,
        chain_seq=chain_seq,
        prev_hash=prev_hash,
        record_hash=record_hash,
        run_id=run_id,
        trace_id=trace_id,
        evidence_ref=evidence_ref,
        details=details,
    )


async def _rollback_quietly(connection: AsyncConnection) -> None:
    """Roll back, and never let a failed rollback replace the error that caused it."""
    with contextlib.suppress(Exception):
        await connection.rollback()


class PostgresAuditStore:
    """One connection per store. The caller owns the connection's lifetime."""

    def __init__(self, connection: AsyncConnection) -> None:
        """Bind an open async connection. One lock serialises its statements, so writers that share the store
        cannot interleave a transaction and roll back another writer's insert."""
        self._conn = connection
        self._lock = asyncio.Lock()

    async def last(self, tenant_id: UUID) -> ChainRecord | None:
        """The tenant's newest record, or None for an empty chain."""
        async with self._lock:
            cursor = await self._conn.execute(
                f"SELECT {_COLUMNS} FROM audit_record WHERE tenant_id = %s ORDER BY chain_seq DESC LIMIT 1",
                (tenant_id,),
            )
            row = await cursor.fetchone()
        return None if row is None else _row_to_record(row)

    async def append(self, record: ChainRecord) -> None:
        """Insert one record. Raises `ValueError` if the tenant already has this `chain_seq`."""
        async with self._lock:
            await self._append(record)

    async def _append(self, record: ChainRecord) -> None:
        try:
            await self._conn.execute(
                f"INSERT INTO audit_record ({_COLUMNS}) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    record.audit_id,
                    record.tenant_id,
                    record.chain_seq,
                    record.at,
                    record.actor,
                    record.component,
                    record.action,
                    record.phase,
                    record.status,
                    record.version,
                    record.run_id,
                    record.trace_id,
                    record.evidence_ref,
                    Jsonb(json.loads(json.dumps(dict(record.details), default=str))),
                    record.prev_hash,
                    record.record_hash,
                ),
            )
            await self._conn.commit()
        except UniqueViolation as exc:
            await _rollback_quietly(self._conn)
            raise ValueError("chain_seq already written for this tenant") from exc
        except BaseException:
            # Any other failure, including a cancelled or timed-out call or a failed commit, leaves the transaction
            # aborted; without this, every later write on the connection fails too. The original error is re-raised
            # even if the rollback itself fails.
            await _rollback_quietly(self._conn)
            raise

    async def list_for_tenant(self, tenant_id: UUID) -> list[ChainRecord]:
        """Every record of the tenant's chain, in sequence order."""
        async with self._lock:
            cursor = await self._conn.execute(
                f"SELECT {_COLUMNS} FROM audit_record WHERE tenant_id = %s ORDER BY chain_seq",
                (tenant_id,),
            )
            return [_row_to_record(row) for row in await cursor.fetchall()]
