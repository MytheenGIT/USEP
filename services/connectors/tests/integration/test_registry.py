"""The connector registry against a real Postgres: one connector, its configuration, a sync and a normalize run.
Skipped unless USEP_TEST_DATABASE_URL is set (see test_postgres.py)."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from db.base import create_engine, create_session_factory, create_tables
from db.connector_registry import ConnectorRegistry
from db.ports_sql import verify_audit_chain
from sqlalchemy import text

URL = os.environ.get("USEP_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs USEP_TEST_DATABASE_URL (a real Postgres)")


@pytest.fixture
async def engine():
    engine = create_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS esl CASCADE"))
    await create_tables(engine)
    yield engine
    await engine.dispose()


async def test_a_sync_is_recorded_across_the_connector_tables(engine) -> None:
    sf = create_session_factory(engine)
    registry = ConnectorRegistry(sf, enabled=True, app_version="test")
    tenant = uuid4()

    user = await registry.get_or_create_user(tenant, "admin")
    connector = await registry.get_or_create_connector(
        tenant_id=tenant, connector_type="jira", url="https://jira.example", project_id="ENG", query=None,
        user_email=None, repo_list=["ENG"], encrypted_password="enc",
    )
    again = await registry.get_or_create_connector(
        tenant_id=tenant, connector_type="jira", url="https://jira.example", project_id="ENG", query=None,
        user_email=None, repo_list=["ENG"], encrypted_password="enc",
    )
    assert again == connector  # same source, same row
    configuration = await registry.record_configuration(connector, user, {"targets": ["ENG"]})

    activity, is_first = await registry.start_activity(connector, user)
    assert is_first
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT connector_status_name FROM connector WHERE id = :c"), {"c": connector}) == "IN_PROGRESS"
    await registry.finish_activity(
        activity, status="SUCCESS", message=None, size=42, hash_key="h", tenant_id=tenant,
        configuration_row_id=configuration, is_first=True, executed_by=user,
    )
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT connector_status_name FROM connector WHERE id = :c"), {"c": connector}) == "SUCCESS"
        by = await conn.execute(text("SELECT ca_executed_by, al_created_by, al_last_update_by, al_last_update_date IS NOT NULL FROM connector_activity, audit_log WHERE ca_id = :a AND al_trace_id = :a"), {"a": activity})
        assert tuple(by.one()) == (user, user, user, True)
    _, second_is_first = await registry.start_activity(connector, user)
    assert not second_is_first

    normalize = await registry.start_normalize(activity)
    await registry.finish_normalize(normalize, status="SUCCESS", details=None, size=7, hash_key="n")

    [listed] = await registry.list_connectors(tenant)
    assert (listed["type"], listed["activities"], listed["has_token"]) == ("JIRA", 2, True)
    assert "connector_password" not in listed
    newest, finished = await registry.list_activities(tenant)  # newest first
    assert newest["status"] == "IN_PROGRESS"
    assert (finished["status"], finished["ingestion_type"]) == ("SUCCESS", "FULL_INGESTION")
    assert await verify_audit_chain(sf, tenant, activity)
    assert [a["trace_type"] for a in (await registry.list_audit(tenant))["items"]] == ["CONNECTOR_ACTIVITY"]
