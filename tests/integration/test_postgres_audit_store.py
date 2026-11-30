"""Integration test: the audit chain over a real Postgres (migrations/0001_audit_record.sql).

Skipped unless USEP_TEST_POSTGRES_DSN is set, for example to a local throwaway database:
    USEP_TEST_POSTGRES_DSN=postgresql://postgres:...@127.0.0.1:55432/usep_audit pytest tests/integration
"""

from __future__ import annotations

import datetime as dt
import os
import pathlib
from uuid import uuid4

import psycopg
import pytest
from tests.fakes.clock import FakeClock

from usep.adapters.postgres.audit_store import PostgresAuditStore
from usep.observability.audit import AuditPhase, AuditWriter, RecordStatus, verify_chain

DSN = os.environ.get("USEP_TEST_POSTGRES_DSN")
MIGRATION = (
    pathlib.Path(__file__).resolve().parents[2]
    / "src/usep/adapters/postgres/migrations/0001_audit_record.sql"
)

pytestmark = pytest.mark.skipif(DSN is None, reason="USEP_TEST_POSTGRES_DSN is not set")


@pytest.fixture
async def connection():
    async with await psycopg.AsyncConnection.connect(DSN) as conn:
        await conn.execute(MIGRATION.read_text())
        await conn.commit()
        yield conn


def _writer(store: PostgresAuditStore, tenant) -> AuditWriter:
    return AuditWriter(store, tenant_id=tenant, clock=FakeClock(), actor="svc", component="C-01")


@pytest.mark.asyncio
async def test_a_chain_written_to_postgres_verifies_when_read_back(connection) -> None:
    tenant = uuid4()
    store = PostgresAuditStore(connection)
    writer = _writer(store, tenant)
    for i in range(3):
        await writer.write(
            action="object.imported",
            phase=AuditPhase.EVENT,
            status=RecordStatus.OK,
            details={"object_id": f"PROJ-{i}", "counts": {"Q-PII": 0}, "flag": True},
            at=dt.datetime(2026, 11, 30, 12, 0, 0, 123456, tzinfo=dt.UTC) + dt.timedelta(seconds=i),
        )

    records = await store.list_for_tenant(tenant)

    verify_chain(records)
    assert [r.details["object_id"] for r in records] == ["PROJ-0", "PROJ-1", "PROJ-2"]


@pytest.mark.asyncio
async def test_the_table_refuses_update_and_delete(connection) -> None:
    tenant = uuid4()
    store = PostgresAuditStore(connection)
    await _writer(store, tenant).write(action="a", phase=AuditPhase.EVENT, status=RecordStatus.OK)

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await connection.execute("UPDATE audit_record SET action = 'x' WHERE tenant_id = %s", (tenant,))
    await connection.rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await connection.execute("DELETE FROM audit_record WHERE tenant_id = %s", (tenant,))
    await connection.rollback()

    assert len(await store.list_for_tenant(tenant)) == 1


@pytest.mark.asyncio
async def test_truncate_is_refused_too(connection) -> None:
    tenant = uuid4()
    store = PostgresAuditStore(connection)
    await _writer(store, tenant).write(action="a", phase=AuditPhase.EVENT, status=RecordStatus.OK)

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await connection.execute("TRUNCATE audit_record")
    await connection.rollback()

    assert len(await store.list_for_tenant(tenant)) == 1


@pytest.mark.asyncio
async def test_a_duplicate_sequence_number_is_refused(connection) -> None:
    tenant = uuid4()
    store = PostgresAuditStore(connection)
    writer = _writer(store, tenant)
    record = await writer.write(action="a", phase=AuditPhase.EVENT, status=RecordStatus.OK)

    with pytest.raises(ValueError, match="already written"):
        await store.append(record)


@pytest.mark.asyncio
async def test_a_failed_insert_does_not_block_the_next_write(connection) -> None:
    import dataclasses

    tenant = uuid4()
    store = PostgresAuditStore(connection)
    record = await _writer(store, tenant).write(action="a", phase=AuditPhase.EVENT, status=RecordStatus.OK)
    broken = dataclasses.replace(record, audit_id=uuid4(), chain_seq=0)  # the table requires chain_seq >= 1

    with pytest.raises(psycopg.errors.CheckViolation):
        await store.append(broken)

    assert (await store.last(tenant)) is not None  # the connection still works
    await _writer(store, tenant).write(action="b", phase=AuditPhase.EVENT, status=RecordStatus.OK)
    assert len(await store.list_for_tenant(tenant)) == 2


@pytest.mark.asyncio
async def test_writers_sharing_one_store_never_leave_a_gap(connection) -> None:
    """Writers that share a store and a tenant race for the same chain head. The database refuses the duplicates,
    so each write either lands or fails. What must hold: the stored chain verifies, and every success is in it."""
    import asyncio

    from usep.observability.audit import AuditWriteError

    tenant = uuid4()
    store = PostgresAuditStore(connection)
    writers = [_writer(store, tenant) for _ in range(4)]
    results = await asyncio.gather(
        *(
            w.write(action=f"a{i}", phase=AuditPhase.EVENT, status=RecordStatus.OK)
            for i, w in enumerate(writers)
        ),
        return_exceptions=True,
    )
    landed = [r for r in results if not isinstance(r, BaseException)]
    assert all(isinstance(r, AuditWriteError) for r in results if isinstance(r, BaseException))
    records = await store.list_for_tenant(tenant)
    verify_chain(records)
    assert len(records) == len(landed) >= 1
