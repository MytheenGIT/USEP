"""The ERD tables: lookups seed once, and a sync run writes one connector activity row."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from common.source_document import SourceType
from common.sync_models import SyncResult, SyncStatus
from db.base import create_engine, create_session_factory, create_tables
from db.erd_models import Connector, ConnectorActivity, ConnectorType, Status, Tenant
from db.erd_store import seed_lookups
from db.repository import SyncRunRepository
from sqlalchemy import func, select


@pytest.fixture
async def store(tmp_path):
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/erd.db")
    await create_tables(engine)
    factory = create_session_factory(engine)
    await seed_lookups(factory)
    yield factory
    await engine.dispose()


def _result(source: SourceType, status: SyncStatus, errors: list[str] | None = None) -> SyncResult:
    now = dt.datetime(2026, 12, 2, 10, 0, tzinfo=dt.UTC)
    return SyncResult(
        run_id=str(uuid.uuid4()), source=source, status=status,
        started_at=now, finished_at=now + dt.timedelta(seconds=5), errors=errors or [],
    )


async def test_seeding_twice_adds_no_duplicate_lookups(store) -> None:
    await seed_lookups(store)
    async with store() as session:
        statuses = await session.scalar(select(func.count()).select_from(Status))
        types = await session.scalar(select(func.count()).select_from(ConnectorType))

    assert statuses == 3  # PASSED, FAILED, IN_PROGRESS
    assert types == 7  # JIRA, CONFLUENCE, FIGMA, GITLAB, GITHUB, SERVICE NOW, ADO


async def test_a_successful_run_writes_one_passed_activity(store) -> None:
    tenant = uuid.uuid4()
    await SyncRunRepository(store, tenant).record(_result(SourceType.JIRA, SyncStatus.SUCCESS))

    async with store() as session:
        activity = (await session.scalars(select(ConnectorActivity))).one()
        connector = await session.get(Connector, activity.connector_id)
        tenant_row = (await session.scalars(select(Tenant))).one()

    assert activity.connector_activity_status_name == "PASSED"
    assert activity.connector_activity_message is None
    assert connector.connector_status_name == "PASSED"
    assert connector.connector_tenant_id == tenant_row.id
    assert tenant_row.t_name == str(tenant)


async def test_a_partial_run_is_a_failed_activity_with_its_error(store) -> None:
    await SyncRunRepository(store, uuid.uuid4()).record(
        _result(SourceType.GITLAB, SyncStatus.PARTIAL, errors=["project 42 returned 503"])
    )

    async with store() as session:
        activity = (await session.scalars(select(ConnectorActivity))).one()

    assert activity.connector_activity_status_name == "FAILED"
    assert activity.connector_activity_message == "project 42 returned 503"


async def test_one_connector_row_per_source_and_tenant(store) -> None:
    tenant = uuid.uuid4()
    repo = SyncRunRepository(store, tenant)
    await repo.record(_result(SourceType.JIRA, SyncStatus.SUCCESS))
    await repo.record(_result(SourceType.JIRA, SyncStatus.FAILED, errors=["timeout"]))
    await repo.record(_result(SourceType.FIGMA, SyncStatus.SUCCESS))

    async with store() as session:
        connectors = (await session.scalars(select(Connector))).all()
        activities = (await session.scalars(select(ConnectorActivity))).all()

    assert len(connectors) == 2
    assert len(activities) == 3


async def test_a_run_without_a_tenant_writes_no_activity(store) -> None:
    await SyncRunRepository(store).record(_result(SourceType.JIRA, SyncStatus.SUCCESS))

    async with store() as session:
        assert (await session.scalars(select(ConnectorActivity))).all() == []


async def test_a_token_in_an_error_url_is_removed_from_the_message(store) -> None:
    error = "GET https://gitlab.example/api/v4/projects/42?private_token=glpat-abc123xyz Authorization: Bearer abc.def.ghi"
    await SyncRunRepository(store, uuid.uuid4()).record(_result(SourceType.GITLAB, SyncStatus.FAILED, errors=[error]))

    async with store() as session:
        message = (await session.scalars(select(ConnectorActivity))).one().connector_activity_message

    assert "glpat-abc123xyz" not in message
    assert "abc.def.ghi" not in message
    assert "projects/42?<query removed>" in message


async def test_a_message_is_capped(store) -> None:
    await SyncRunRepository(store, uuid.uuid4()).record(
        _result(SourceType.JIRA, SyncStatus.PARTIAL, errors=["object timed out " * 500])
    )

    async with store() as session:
        message = (await session.scalars(select(ConnectorActivity))).one().connector_activity_message

    assert len(message) == 2000


@pytest.mark.skip(reason="SQLite serialises writes; run this against Postgres (the real race) in the integration suite")
async def test_two_first_runs_for_one_tenant_both_succeed(store) -> None:
    import asyncio

    tenant = uuid.uuid4()
    repo = SyncRunRepository(store, tenant)
    await asyncio.gather(
        repo.record(_result(SourceType.JIRA, SyncStatus.SUCCESS)),
        repo.record(_result(SourceType.CONFLUENCE, SyncStatus.SUCCESS)),
    )

    async with store() as session:
        tenants = (await session.scalars(select(Tenant))).all()
        activities = (await session.scalars(select(ConnectorActivity))).all()

    assert len(tenants) == 1
    assert len(activities) == 2


async def test_a_failed_activity_write_keeps_the_sync_run_record(store, monkeypatch) -> None:
    import db.repository as repository
    from db.models import SyncRunRecord
    from sqlalchemy.exc import OperationalError

    async def broken(*args, **kwargs):
        raise OperationalError("insert", {}, Exception("disk full"))

    monkeypatch.setattr(repository, "write_activity", broken)
    await SyncRunRepository(store, uuid.uuid4()).record(_result(SourceType.JIRA, SyncStatus.SUCCESS))

    async with store() as session:
        runs = (await session.scalars(select(SyncRunRecord))).all()

    assert len(runs) == 1
