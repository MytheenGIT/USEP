"""Writes and seeds the ERD tables: lookup values, one tenant, one connector per source, and connector activity.

`connector_password` is part of the ERD, but this module never writes it: a token is entered through the admin
console and kept by the secret store (decision D4 in docs/observability-integration-master-plan.md). Until D4 is
answered, the column stays NULL.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from uuid import UUID

from db.erd_models import (
    ConfigType,
    Connector,
    ConnectorActivity,
    ConnectorType,
    Role,
    ScheduleType,
    Status,
    Tenant,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from usep.ingestion.sensitive.detector import detect

logger = logging.getLogger(__name__)

# (model, unique column, value, extra columns)
LOOKUPS: tuple[tuple[type, str, str, dict[str, str]], ...] = (
    (Status, "type", "PASSED", {"name": "Passed"}),
    (Status, "type", "FAILED", {"name": "Failed"}),
    (Status, "type", "IN_PROGRESS", {"name": "In progress"}),
    (ConnectorType, "type", "JIRA", {"name": "Jira"}),
    (ConnectorType, "type", "CONFLUENCE", {"name": "Confluence"}),
    (ConnectorType, "type", "FIGMA", {"name": "Figma"}),
    (ConnectorType, "type", "GITLAB", {"name": "GitLab"}),
    (ConnectorType, "type", "GITHUB", {"name": "GitHub"}),
    (ConnectorType, "type", "SERVICE NOW", {"name": "ServiceNow"}),
    (ConnectorType, "type", "ADO", {"name": "Azure DevOps"}),  # not in the ERD; the code has it (D5)
    (Role, "role_type", "ADMIN", {}),
    (ScheduleType, "st_type", "FULL DATA INGESTION", {}),
    (ScheduleType, "st_type", "DELTA INGESTION", {}),
    (ConfigType, "config_type", "INGESTION", {"config_type_description": "Ingestion settings"}),
    (ConfigType, "config_type", "LLM", {"config_type_description": "Language model settings"}),
    (ConfigType, "config_type", "DATA", {"config_type_description": "Data settings"}),
)

# The code's source names to the ERD's connector types.
CONNECTOR_TYPE_OF_SOURCE = {
    "jira": "JIRA",
    "confluence": "CONFLUENCE",
    "figma": "FIGMA",
    "gitlab": "GITLAB",
    "github": "GITHUB",
    "servicenow": "SERVICE NOW",
    "ado": "ADO",
}

# The sync's result to the ERD's status. A partial run is a failure for the activity log (decision D3).
STATUS_OF_RESULT = {"success": "PASSED", "partial": "FAILED", "failed": "FAILED"}

MESSAGE_LIMIT = 2000  # characters; the full error count is not stored here
WITHHELD_MESSAGE = "message withheld: matched a sensitive-data pattern"
_URL_QUERY = re.compile(r"(https?://[^\s?#]+)\?[^\s#]*")
_SECRET_IN_TEXT = re.compile(
    r"(?i)\b(token|private_token|access_token|api[_-]?key|secret|password|pat|authorization)\s*[=:]\s*"
    r"(?:(?:bearer|basic)\s+)?\S+"
)


async def seed_lookups(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Insert the lookup values that are missing. Running it again changes nothing."""
    async with session_factory() as session:
        for model, column, value, extra in LOOKUPS:
            key = getattr(model, column)
            existing = await session.scalar(select(model).where(key == value))
            if existing is None:
                session.add(model(**{column: value}, **extra))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()  # another replica seeded the same rows first
            logger.info("lookup rows were seeded by another process")


async def _get_or_create_tenant(session: AsyncSession, tenant_id: UUID) -> Tenant:
    name = str(tenant_id)
    tenant = await session.scalar(select(Tenant).where(Tenant.t_name == name))
    if tenant is None:
        tenant = Tenant(t_name=name)
        session.add(tenant)
        await session.flush()
    return tenant


async def _get_or_create_connector(session: AsyncSession, tenant: Tenant, source: str) -> Connector:
    type_code = CONNECTOR_TYPE_OF_SOURCE[source]
    connector_type = await session.scalar(select(ConnectorType).where(ConnectorType.type == type_code))
    connector = await session.scalar(
        select(Connector).where(
            Connector.connector_tenant_id == tenant.id, Connector.connector_type_id == connector_type.id
        )
    )
    if connector is None:
        connector = Connector(connector_tenant_id=tenant.id, connector_type_id=connector_type.id)
        session.add(connector)
        await session.flush()
    return connector


def _message(errors: list[str]) -> str | None:
    """The error text for the activity row, or None.

    A detector match withholds the whole text. Otherwise URL query strings and secret-like values are removed, and
    the text is capped. Error text often carries request URLs with tokens in the query string.
    """
    if not errors:
        return None
    text = "; ".join(errors)
    if detect(text).matched:
        return WITHHELD_MESSAGE
    text = _URL_QUERY.sub(r"\1?<query removed>", text)
    text = _SECRET_IN_TEXT.sub(r"\1=<withheld>", text)
    return text[:MESSAGE_LIMIT]


async def write_activity(
    session: AsyncSession,
    tenant_id: UUID,
    source: str,
    result: str,
    started_at: datetime,
    finished_at: datetime,
    errors: list[str],
) -> ConnectorActivity:
    """Record one sync run as a connector activity, in a savepoint of the caller's transaction.

    Two first runs for the same tenant can race to create the tenant row. The loser's insert fails, its savepoint
    rolls back, and the second attempt finds the row the winner created.
    """
    for attempt in (1, 2):
        try:
            async with session.begin_nested():
                tenant = await _get_or_create_tenant(session, tenant_id)
                connector = await _get_or_create_connector(session, tenant, source)
                status = STATUS_OF_RESULT[result]
                connector.connector_status_name = status
                activity = ConnectorActivity(
                    connector_id=connector.id,
                    connector_activity_start_time=started_at,
                    connector_activity_endtime=finished_at,
                    connector_activity_status_name=status,
                    connector_activity_message=_message(errors),
                )
                session.add(activity)
                await session.flush()
            return activity
        except IntegrityError:
            if attempt == 2:
                raise
    raise AssertionError("unreachable: the loop returns or raises")
