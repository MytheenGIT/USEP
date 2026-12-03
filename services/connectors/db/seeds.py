"""The lookup rows the workbook names. Postgres gets them from db/init/001_schema.sql; SQLite (the tests) from here."""

from __future__ import annotations

from db.models import ConfigTypeRow, ConnectorTypeRow, GroupRow, ScheduleTypeRow, StatusRow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from usep.core.ids import new_id

_STATUS = [("PASSED", "Passed"), ("FAILED", "Failed"), ("IN_PROGRESS", "In progress")]
_CONNECTOR_TYPES = [
    ("JIRA", "Jira"), ("CONFLUENCE", "Confluence"), ("FIGMA", "Figma"), ("GITLAB", "GitLab"),
    ("GITHUB", "GitHub"), ("SERVICE_NOW", "ServiceNow"), ("ADO", "Azure DevOps"),
]
_SCHEDULE_TYPES = ["FULL_DATA_INGESTION", "DELTA_INGESTION"]
_CONFIG_TYPES = ["INGESTION", "LLM", "DATA"]


async def seed_lookups(session: AsyncSession) -> None:
    if await session.scalar(select(GroupRow.id).where(GroupRow.role_type == "ADMIN")) is None:
        session.add(GroupRow(id=new_id(), role_type="ADMIN"))
    for type_, name in _STATUS:
        if await session.scalar(select(StatusRow.id).where(StatusRow.type == type_)) is None:
            session.add(StatusRow(id=new_id(), type=type_, name=name))
    for type_, name in _CONNECTOR_TYPES:
        if await session.scalar(select(ConnectorTypeRow.id).where(ConnectorTypeRow.type == type_)) is None:
            session.add(ConnectorTypeRow(id=new_id(), type=type_, name=name))
    for value in _SCHEDULE_TYPES:
        if await session.scalar(select(ScheduleTypeRow.id).where(ScheduleTypeRow.st_type == value)) is None:
            session.add(ScheduleTypeRow(id=new_id(), st_type=value))
    for value in _CONFIG_TYPES:
        if await session.scalar(select(ConfigTypeRow.id).where(ConfigTypeRow.config_type == value)) is None:
            session.add(ConfigTypeRow(id=new_id(), config_type=value))
    await session.commit()
