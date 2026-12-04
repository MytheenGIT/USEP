"""Checks that need a real Postgres. Skipped unless USEP_TEST_DATABASE_URL is set, e.g.

    docker run -d --name usep-pg -e POSTGRES_USER=usep -e POSTGRES_PASSWORD=usep -e POSTGRES_DB=usep_check -p 55432:5432 postgres:18
    USEP_TEST_DATABASE_URL=postgresql+asyncpg://usep:usep@localhost:55432/usep_check pytest tests/integration
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from db.base import create_engine, create_session_factory, create_tables
from db.models import AuditLogRow, CursorRow
from db.ports_sql import SqlAuditWriter, verify_audit_chain
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from usep.adapters.local_files.object_store import FileObjectStore
from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.ingestion.ports.audit import AuditEvent
from usep.ingestion.raw.sealed import open_stored

URL = os.environ.get("USEP_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs USEP_TEST_DATABASE_URL (a real Postgres)")


@pytest.fixture
async def engine():
    engine = create_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS esl CASCADE"))  # the usep schema; create_tables rebuilds it
    await create_tables(engine)
    yield engine
    await engine.dispose()


async def _new_tenant(engine) -> UUID:
    """audit_log.tenant_id references tenant(id), so audit tests need a real tenant row."""
    tenant = uuid4()
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO tenant (id, t_name) VALUES (:id, 'test')"), {"id": tenant})
    return tenant


async def test_tables_are_created_and_creating_them_twice_is_harmless(engine) -> None:
    await create_tables(engine)
    async with engine.connect() as conn:
        names = {r[0] for r in await conn.execute(text("select tablename from pg_tables where schemaname='esl'"))}
    assert {"sync_cursor", "quarantine_record", "audit_log", "run_snapshot", "ingestion_sync_runs"} <= names


async def test_audit_events_can_be_added_but_never_changed_or_removed(engine) -> None:
    from datetime import UTC, datetime

    tenant, trace = await _new_tenant(engine), uuid4()
    sf = create_session_factory(engine)
    await SqlAuditWriter(sf, tenant, trace, "t").record(AuditEvent(source="jira", action="a", status="ok", at=datetime.now(UTC)))
    assert await verify_audit_chain(sf, tenant, trace)

    for statement in ("UPDATE audit_log SET al_status = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(DBAPIError) as caught:
            async with engine.begin() as conn:
                await conn.execute(text(statement))
        assert "append-only" in str(caught.value)
    async with sf() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLogRow)) == 1


async def test_several_processes_syncing_the_same_scope_at_once(engine, tmp_path) -> None:
    processes, docs = 6, 20
    tenant = await _new_tenant(engine)
    kek = base64.b64encode(os.urandom(32)).decode()
    env = {
        **os.environ, "TENANT": str(tenant), "DATABASE_URL": URL, "STORE_DIR": str(tmp_path / "raw"),
        "KEK_B64": kek, "DOC_COUNT": str(docs), "PYTHONPATH": os.pathsep.join(sys.path),
    }
    worker = Path(__file__).with_name("mp_worker.py")
    running = [subprocess.Popen([sys.executable, str(worker)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(processes)]
    outputs = [p.communicate(timeout=120) for p in running]
    assert all(p.returncode == 0 for p in running), [o[1][-600:] for o in outputs]
    results = [json.loads(out.strip().splitlines()[-1]) for out, _ in outputs]

    sf = create_session_factory(engine)
    async with sf() as session:
        cursor = await session.scalar(select(CursorRow.cursor).where(CursorRow.tenant_id == tenant))
    # every document is stored and readable. The index check is not atomic, so processes that race on the same
    # object can each store a copy (each run has its own folder): at least one per document, never a missing one.
    store = FileObjectStore(tmp_path / "raw")
    prefix = f"raw_data/{tenant}/none/"
    stored = [k for k in await store.list_keys(prefix) if "/_index/" not in k]
    names = {key.rsplit("/", 1)[1].removesuffix(".json") for key in stored}
    assert names == {f"ENG-{i}" for i in range(docs)}
    assert len(stored) >= docs
    keys = LocalKeyEncryption(base64.b64decode(kek))
    for key in stored:
        plain = await open_stored(await store.get(key), key, tenant, keys)
        assert json.loads(plain)["key"] == key.rsplit("/", 1)[1].removesuffix(".json")
    assert [f for f in (tmp_path / "raw").rglob(".part-*")] == []  # no half-written files left
    # every run has its own intact audit chain, and nothing failed
    for result in results:
        assert result["status"] == "success", result
        assert await verify_audit_chain(sf, tenant, UUID(result["connector_activity_id"]))
    assert cursor == f"2026-01-01T00:00:{docs - 1:02d}.000Z"
