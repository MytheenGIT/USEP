"""Connector configurations, their saved results and file blobs, kept in Postgres: the Connectors page's only store.

A configuration's name, status and connector settings live in ``console_configuration``. What each connector returned
(so one can be added or refetched without reading the others again) lives in ``console_saved_result``, and the text of
files read for GitHub in ``console_blob``. Nothing is written to files, and tokens are never stored here.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

from common.source_document import SourceDocument
from console_api.documents import dump_documents
from console_api.documents import load_documents as read_documents
from console_api.models import Configuration
from db.models import ConsoleBlobRow, ConsoleConfigurationRow, ConsoleSavedResultRow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_BLOB = re.compile(r"^[0-9a-f]{7,64}$")


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise KeyError(value) from None


def _when(iso: str) -> datetime:
    value = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class ConfigurationStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def save(self, config: Configuration) -> None:
        async with self._sf() as session, session.begin():
            await session.merge(
                ConsoleConfigurationRow(
                    id=_uuid(config.id), tenant_id=_uuid(config.tenant_id), created_at=_when(config.created_at),
                    status=config.status, doc=config.model_dump(mode="json"),
                )
            )

    async def get(self, tenant_id: str, config_id: str) -> Configuration | None:
        try:
            key, tenant = _uuid(config_id), _uuid(tenant_id)
        except KeyError:
            return None
        async with self._sf() as session:
            row = await session.get(ConsoleConfigurationRow, key)
        if row is None or row.tenant_id != tenant:
            return None
        try:
            return Configuration.model_validate(row.doc)
        except ValueError:  # saved by an older version of the schema
            return None

    async def list(self, tenant_id: str) -> list[Configuration]:
        try:
            tenant = _uuid(tenant_id)
        except KeyError:
            return []
        async with self._sf() as session:
            rows = (
                await session.execute(
                    select(ConsoleConfigurationRow).where(ConsoleConfigurationRow.tenant_id == tenant)
                    .order_by(ConsoleConfigurationRow.created_at.desc())
                )
            ).scalars().all()
        items: list[Configuration] = []
        for row in rows:
            try:
                items.append(Configuration.model_validate(row.doc))
            except ValueError:
                continue
        return items

    async def save_documents(self, config_id: str, source: str, documents: list[SourceDocument]) -> None:
        """What one source returned for this configuration, replacing what was saved before."""
        async with self._sf() as session, session.begin():
            await session.merge(
                ConsoleSavedResultRow(
                    configuration_id=_uuid(config_id), source=source, documents=dump_documents(documents), saved_at=datetime.now(UTC)
                )
            )

    async def load_documents(self, config_id: str, source: str) -> list[SourceDocument] | None:
        """The saved documents of one source, or None when there are none or they cannot be read back."""
        async with self._sf() as session:
            row = await session.get(ConsoleSavedResultRow, (_uuid(config_id), source))
        return None if row is None else read_documents(source, row.documents)

    async def save_blob(self, config_id: str, blob_sha: str, record: dict) -> None:
        """One file's text, kept once per blob id: the same file in many pull requests, or read again later, is stored once."""
        if not _BLOB.match(blob_sha):
            raise KeyError(blob_sha)
        async with self._sf() as session, session.begin():
            await session.merge(ConsoleBlobRow(configuration_id=_uuid(config_id), blob_sha=blob_sha, record=record))

    async def load_blob(self, config_id: str, blob_sha: str) -> dict | None:
        if not _BLOB.match(blob_sha):
            raise KeyError(blob_sha)
        async with self._sf() as session:
            row = await session.get(ConsoleBlobRow, (_uuid(config_id), blob_sha))
        return None if row is None else row.record

    async def mark_interrupted(self) -> None:
        """A restart kills in-flight jobs: show them as failed instead of processing forever. The exception is a
        configuration that already has the saved results of every connector it uses: it was only being refetched
        (by the admin or on schedule), so it goes back to ready, its results untouched."""
        async with self._sf() as session, session.begin():
            rows = (
                await session.execute(
                    select(ConsoleConfigurationRow).where(ConsoleConfigurationRow.status.in_(("submitted", "processing")))
                )
            ).scalars().all()
            for row in rows:
                try:
                    config = Configuration.model_validate(row.doc)
                except ValueError:
                    continue
                if config.status == "processing" and await self._has_results(session, config):
                    config.status = "ready"
                    config.status_detail = "A refetch was interrupted by a service restart. The saved results are unchanged."
                else:
                    config.status = "failed"
                    config.status_detail = "Processing was interrupted by a service restart. Submit the configuration again."
                row.status = config.status
                row.doc = config.model_dump(mode="json")

    async def _has_results(self, session: AsyncSession, config: Configuration) -> bool:
        for key, connector in config.connectors.items():
            if connector.enabled and await session.get(ConsoleSavedResultRow, (_uuid(config.id), key)) is None:
                return False
        return True
