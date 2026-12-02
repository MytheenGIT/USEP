from __future__ import annotations

import json
import logging
from uuid import UUID

from common.sync_models import SyncResult
from db.erd_store import write_activity
from db.models import SyncRunRecord
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)


class SyncRunRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], tenant_id: UUID | None = None) -> None:
        self._session_factory = session_factory
        self._tenant_id = tenant_id

    async def record(self, result: SyncResult) -> None:
        async with self._session_factory() as session:
            if self._tenant_id is not None:  # the ERD's connector activity; a failure here must not drop the run record
                try:
                    await write_activity(
                        session, self._tenant_id, result.source.value, result.status.value,
                        result.started_at, result.finished_at, list(result.errors),
                    )
                except SQLAlchemyError:
                    logger.warning("connector activity not recorded", extra={"source": result.source.value})
            session.add(
                SyncRunRecord(
                    source=result.source.value,
                    status=result.status.value,
                    started_at=result.started_at,
                    finished_at=result.finished_at,
                    documents_count=result.documents_count,
                    run_id=result.run_id or None,
                    cursor=json.dumps(result.cursors, sort_keys=True),
                    errors=result.errors,
                )
            )
            await session.commit()

    async def list_recent(self, limit: int = 20) -> list[SyncRunRecord]:
        async with self._session_factory() as session:
            rows = await session.execute(
                select(SyncRunRecord).order_by(SyncRunRecord.finished_at.desc()).limit(limit)
            )
            return list(rows.scalars().all())
