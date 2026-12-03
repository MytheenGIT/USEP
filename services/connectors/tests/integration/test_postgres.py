"""Checks that need a real Postgres. Skipped unless USEP_TEST_DATABASE_URL is set. The database name must end in
``_test``: these tests drop and rebuild the esl schema in it, so they refuse any other database. Example:

    docker exec <postgres container> psql -U usep -d postgres -c "CREATE DATABASE usep_check_test"
    USEP_TEST_DATABASE_URL=postgresql+asyncpg://usep:usep@localhost:5432/usep_check_test pytest tests/integration

The schema is built from db/init/001_schema.sql, the same file the Docker db-init service runs.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from db.base import create_engine, create_session_factory
from db.bootstrap import ensure_tenant_and_admin
from db.models import AuditLogRow, ConnectorActivityRow
from db.ports_sql import SqlAuditWriter, verify_audit_chain
from usep.adapters.local_files.object_store import FileObjectStore
from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.ingestion.ports.audit import AuditEvent
from usep.ingestion.raw.envelope import open_envelope, parse

URL = os.environ.get("USEP_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs USEP_TEST_DATABASE_URL (a real Postgres)")
if URL and not (make_url(URL).database or "").endswith("_test"):
    raise RuntimeError("USEP_TEST_DATABASE_URL must name a database ending in _test: these tests rebuild the esl schema")

SCHEMA_SQL = Path(__file__).resolve().parents[2] / "db" / "init" / "001_schema.sql"
TABLES = {
    "tenant", "groups", "status", "connector_type", "trace_type", "schedule_type", "config_type", "avatar", "users",
    "connector", "connector_activity", "configuration", "schedule", "audit_log", "normalization",
}


@pytest.fixture
async def engine():
    engine = create_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS esl CASCADE"))
        raw = await conn.get_raw_connection()  # asyncpg runs the whole script with its simple-query protocol
        await raw.driver_connection.execute(SCHEMA_SQL.read_text())
    yield engine
    await engine.dispose()


async def test_the_schema_has_exactly_the_workbook_tables(engine) -> None:
    async with engine.connect() as conn:
        names = {r[0] for r in await conn.execute(text("select table_name from information_schema.tables where table_schema = 'esl'"))}
    assert names == TABLES


async def test_audit_events_are_chained_and_never_changed_or_removed(engine) -> None:
    tenant, trace = uuid4(), uuid4()
    sf = create_session_factory(engine)
    await ensure_tenant_and_admin(engine, tenant, "", "")
    await SqlAuditWriter(sf, tenant, trace, "t").record(AuditEvent(source="jira", action="a", status="ok", at=datetime.now(UTC)))
    await SqlAuditWriter(sf, tenant, trace, "t").record(AuditEvent(source="jira", action="b", status="ok", at=datetime.now(UTC)))
    assert await verify_audit_chain(sf, tenant, trace)

    for statement in ("UPDATE esl.audit_log SET details = 'x'", "DELETE FROM esl.audit_log"):
        with pytest.raises(DBAPIError) as caught:
            async with engine.begin() as conn:
                await conn.execute(text(statement))
        assert "append-only" in str(caught.value)
    async with sf() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLogRow).where(AuditLogRow.tenant_id == tenant)) == 2


async def test_the_bootstrap_keeps_one_tenant_and_one_admin(engine) -> None:
    tenant = uuid4()
    for _ in range(2):
        await ensure_tenant_and_admin(engine, tenant, "admin-test@usep.local", "hash-value")
    async with engine.connect() as conn:
        assert (await conn.execute(text("select count(*) from esl.tenant"))).scalar() == 1
        assert (await conn.execute(text("select count(*) from esl.users"))).scalar() == 1


async def test_several_processes_syncing_at_once_each_record_one_run(engine, tmp_path) -> None:
    processes, docs = 6, 20
    tenant = uuid4()
    await ensure_tenant_and_admin(engine, tenant, "", "")
    kek = base64.b64encode(os.urandom(32)).decode()
    env = {
        **os.environ, "TENANT": str(tenant), "DATABASE_URL": URL, "STORE_DIR": str(tmp_path / "raw"),
        "KEK_B64": kek, "DOC_COUNT": str(docs), "PYTHONPATH": os.pathsep.join(sys.path),
    }
    worker = Path(__file__).with_name("mp_worker.py")
    running = [subprocess.Popen([sys.executable, str(worker)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(processes)]
    outputs = [p.communicate(timeout=180) for p in running]
    assert all(p.returncode == 0 for p in running), [o[1][-600:] for o in outputs]
    results = [json.loads(out.strip().splitlines()[-1]) for out, _ in outputs]

    sf = create_session_factory(engine)
    async with sf() as session:
        activities = list((await session.scalars(select(ConnectorActivityRow))).all())
    assert sorted(str(a.id) for a in activities) == sorted(r["connector_activity_id"] for r in results)
    assert all(r["status"] == "success" for r in results), results

    keys = LocalKeyEncryption(base64.b64decode(kek))
    store = FileObjectStore(tmp_path / "raw")
    raw_files = [p for p in (tmp_path / "raw").rglob("*.json") if "raw_data" in p.parts]
    assert len(raw_files) == processes * docs  # every run wrote its own folder, one file per document
    for path in raw_files[:10]:
        key = path.relative_to(tmp_path / "raw").as_posix()
        envelope = parse(await store.get(key))
        data_key = await keys.unwrap(tenant, envelope.wrapped_key, envelope.kek_id)
        assert json.loads(open_envelope(envelope, data_key, aad=key.encode()))["key"].startswith("ENG-")
    for result in results:
        assert await verify_audit_chain(sf, tenant, UUID(result["connector_activity_id"]))


async def test_concurrent_first_runs_of_one_connector_create_one_row(engine) -> None:
    import asyncio

    from db.connector_registry import ConnectorRegistry

    tenant = uuid4()
    await ensure_tenant_and_admin(engine, tenant, "", "")
    registry = ConnectorRegistry(create_session_factory(engine), tenant, enabled=True)
    ids = await asyncio.gather(*(
        registry.get_or_create_connector(
            tenant_id=tenant, connector_type="jira", url="https://race.example", project_id="ENG", query=None,
            user_email="a@b.c", repo_list=[], encrypted_password=None,
        )
        for _ in range(12)
    ))
    assert len(set(ids)) == 1
    async with engine.connect() as conn:
        assert (await conn.execute(text("select count(*) from esl.connector where connector_tenant_id = :t"), {"t": str(tenant)})).scalar() == 1
