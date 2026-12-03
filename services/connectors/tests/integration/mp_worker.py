"""One process of the multi-process check: syncs one connector against a shared Postgres and a shared file store,
then prints a one-line JSON summary. Run by test_postgres.py; not a test itself."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from common.connector_base import ScopeFetch
from common.source_document import SourceDocument, SourceType
from db.base import create_engine, create_session_factory
from db.connector_registry import ConnectorRegistry
from db.ports_sql import SqlAuditWriter
from sync_service import SyncService
from usep.adapters.local_files.object_store import FileObjectStore
from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.core.clock import SystemClock
from usep.ingestion.cursor.manager import CursorManager
from usep.ingestion.raw.writer import RawPayloadWriter


class Connector:
    source = SourceType.JIRA
    scopes = ["ENG"]

    def __init__(self, count: int) -> None:
        self._count = count

    async def fetch_scope(self, scope: str, cursor: str | None) -> ScopeFetch:
        docs = [
            SourceDocument(
                source=SourceType.JIRA, source_type="issue", source_object_id=f"ENG-{i}", source_url="https://x/browse",
                retrieved_at=datetime.now(UTC), raw_payload={"key": f"ENG-{i}", "summary": f"issue {i}"},
                source_version=f"2026-01-01T00:00:{i:02d}.000Z", title="t",
            )
            for i in range(self._count)
        ]
        await asyncio.sleep(0.05)  # let the other processes get to the same objects
        return ScopeFetch(documents=docs)


class _Log:
    async def publish_raw(self, event) -> None:
        return None


async def main() -> None:
    tenant = UUID(os.environ["TENANT"])
    engine = create_engine(os.environ["DATABASE_URL"])
    sf = create_session_factory(engine)
    store = FileObjectStore(Path(os.environ["STORE_DIR"]))
    keys = LocalKeyEncryption(base64.b64decode(os.environ["KEK_B64"]))
    registry = ConnectorRegistry(sf, tenant, enabled=True)
    connector_id = await registry.get_or_create_connector(
        tenant_id=tenant, connector_type="jira", url="https://x", project_id=None, query=None,
        user_email=None, repo_list=[], encrypted_password=None,
    )
    service = SyncService(
        connectors={"jira": Connector(int(os.environ["DOC_COUNT"]))},
        cursor_manager_factory=lambda cursor_store: CursorManager(cursor_store, overlap_seconds=0),
        writer_factory=lambda activity_id, audit, started_at, connector_row_id=None: RawPayloadWriter(
            store, keys, _Log(), audit, SystemClock(), tenant, activity_id, started_at, connector_id=connector_row_id,
        ),
        audit_writer_factory=lambda trace_id: SqlAuditWriter(sf, tenant, trace_id, "mp"),
        connector_registry=registry,
        connector_ids={"jira": connector_id},
        tenant_id=tenant,
    )
    result = await service.sync_source("jira")
    await engine.dispose()
    print(json.dumps({"connector_activity_id": result.connector_activity_id, "status": result.status.value,
                      "documents": result.documents_count, "errors": result.errors}))


if __name__ == "__main__":
    asyncio.run(main())
