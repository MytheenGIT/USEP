"""Connector -> SyncService -> foundation writer -> encrypted object in S3 (mocked), with the
real SQL index, cursor store and quarantine on SQLite, and the real key wrapping."""

from __future__ import annotations

import json
import os
from uuid import uuid4

import boto3
import pytest
from common.event_publisher import LogEventPublisher
from common.source_document import SourceType
from common.sync_models import SyncStatus
from db.base import create_engine, create_session_factory, create_tables
from db.models import AuditLogRow, QuarantineRow, RunSnapshotRow
from db.ports_sql import SqlAuditWriter, SqlCursorStore, SqlQuarantine, SqlRunSnapshots, verify_audit_chain
from moto import mock_aws
from sqlalchemy import select
from sync_service import SyncService, scope_id
from tests.conftest import FakeConnector, make_source_document

from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.adapters.s3.object_store import S3ObjectStore
from usep.core.clock import SystemClock
from usep.ingestion.cursor.manager import CursorManager
from usep.ingestion.raw.sealed import open_stored
from usep.ingestion.raw.writer import RawPayloadWriter

TENANT = uuid4()
SCOPE = "project = A"


class Stack:
    def __init__(self, session_factory, s3, connector, store=None) -> None:
        self.session_factory = session_factory
        self.s3 = s3
        self.keys = LocalKeyEncryption(os.urandom(32))
        self.cursors = SqlCursorStore(session_factory, TENANT)
        quarantine = SqlQuarantine(session_factory)
        store = store or S3ObjectStore(s3, "raw")
        self.store = store
        self.service = SyncService(
            connectors={"jira": connector},
            cursor_manager=CursorManager(self.cursors, overlap_seconds=0),
            writer_factory=lambda connector_activity_id, audit, **_kw: RawPayloadWriter(
                store, self.keys, LogEventPublisher(), quarantine, audit, SystemClock(), TENANT, connector_activity_id
            ),
            audit_writer_factory=lambda connector_activity_id: SqlAuditWriter(session_factory, TENANT, connector_activity_id, "test"),
            record_snapshot=lambda connector_activity_id, source, scopes: SqlRunSnapshots(session_factory, TENANT).record(
                connector_activity_id, source, {"scopes": scopes, "base_url": "https://x", "api_token": "SECRET", "email": "a@b.c"}
            ),
        )

    def object_keys(self) -> list[str]:
        keys = [o["Key"] for o in self.s3.list_objects_v2(Bucket="raw").get("Contents", [])]
        return [k for k in keys if k.startswith("raw_data/") and "/_index/" not in k]


@pytest.fixture
async def make_stack(tmp_path):
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/ingest.db")
    await create_tables(engine)
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="raw")
        yield lambda connector, store=None: Stack(create_session_factory(engine), s3, connector, store)
    await engine.dispose()


def _doc(object_id="ABC-1", version="2026-01-01T00:00:00.000Z", **payload):
    doc = make_source_document(source_object_id=object_id, source_version=version)
    doc.raw_payload = {"key": object_id, **payload}
    return doc


async def test_a_clean_document_lands_as_plain_json_in_s3(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [_doc(summary="Checkout is slow")], scopes=[SCOPE]))

    result = await stack.service.sync_source("jira")

    assert result.status == SyncStatus.SUCCESS and result.documents_count == 1
    [key] = stack.object_keys()
    assert key.startswith(f"raw_data/{TENANT}/none/") and key.endswith("/ABC-1.json")
    blob = await stack.store.get(key)
    assert json.loads(blob) == {"key": "ABC-1", "summary": "Checkout is slow"}  # plain, and the envelope is not stored


async def test_a_document_with_a_secret_lands_encrypted_and_can_be_read_back(make_stack) -> None:
    secret = "glpat-" + "a" * 20  # a GitLab token shape, which the sensitive scan flags
    stack = make_stack(FakeConnector(SourceType.JIRA, [_doc(summary=f"deploy with {secret}")], scopes=[SCOPE]))

    await stack.service.sync_source("jira")

    [key] = stack.object_keys()
    blob = await stack.store.get(key)
    assert secret.encode() not in blob  # ciphertext only
    assert json.loads(await open_stored(blob, key, TENANT, stack.keys))["summary"] == f"deploy with {secret}"

    assert await stack.cursors.get_cursor(f"jira:{SCOPE}:live") == "2026-01-01T00:00:00.000Z"


async def test_second_run_with_unchanged_data_writes_nothing_new(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [_doc(summary="same")], scopes=[SCOPE]))

    await stack.service.sync_source("jira")
    keys_after_first = stack.object_keys()
    second = await stack.service.sync_source("jira")

    assert second.status == SyncStatus.SUCCESS
    assert stack.object_keys() == keys_after_first


async def test_changed_document_gets_a_new_object_and_keeps_the_old_one(make_stack) -> None:
    connector = FakeConnector(SourceType.JIRA, [_doc(summary="v1")], scopes=[SCOPE])
    stack = make_stack(connector)
    await stack.service.sync_source("jira")

    connector._documents = [_doc(version="2026-01-02T00:00:00.000Z", summary="v2")]
    await stack.service.sync_source("jira")

    assert len(stack.object_keys()) == 2
    assert await stack.cursors.get_cursor(f"jira:{SCOPE}:live") == "2026-01-02T00:00:00.000Z"


async def test_personal_data_is_masked_before_it_is_stored(make_stack) -> None:
    doc = _doc(description="card on file 4111 1111 1111 1111")
    stack = make_stack(FakeConnector(SourceType.JIRA, [doc], scopes=[SCOPE]))

    result = await stack.service.sync_source("jira")

    assert result.documents_count == 1 and result.errors == []
    [key] = stack.object_keys()
    stored = await stack.store.get(key)
    assert b"4111" not in stored and b"[REDACTED:CARD]" in stored
    async with stack.session_factory() as session:
        assert (await session.scalars(select(QuarantineRow))).all() == []
    assert await stack.cursors.get_cursor(f"jira:{SCOPE}:live") == "2026-01-01T00:00:00.000Z"


async def test_s3_failure_holds_the_cursor_so_the_object_is_retried(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [_doc(summary="x")], scopes=[SCOPE]))
    real_put = stack.store.put

    async def broken_put(key, data):
        raise OSError("s3 unavailable")

    stack.store.put = broken_put
    first = await stack.service.sync_source("jira")
    assert first.status == SyncStatus.PARTIAL and first.documents_count == 0
    # The cursor is held at the failed object's own version, so the next run fetches it again.
    assert await stack.cursors.get_cursor(f"jira:{SCOPE}:live") == "2026-01-01T00:00:00.000Z"
    assert stack.object_keys() == []

    stack.store.put = real_put
    second = await stack.service.sync_source("jira")
    assert second.documents_count == 1 and len(stack.object_keys()) == 1


async def test_every_run_has_a_verifiable_hash_chained_audit_trail(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [_doc(summary="x")], scopes=[SCOPE]))

    result = await stack.service.sync_source("jira")

    from uuid import UUID

    connector_activity_id = UUID(result.connector_activity_id)
    async with stack.session_factory() as session:
        rows = list((await session.scalars(select(AuditLogRow).where(AuditLogRow.trace_id == connector_activity_id).order_by(AuditLogRow.id))).all())
    actions = [r.action for r in rows]
    assert "object.imported" in actions and actions[-1] == "sync"  # writer events and sync events share one chain
    assert rows[0].prev_hash is None and all(r.prev_hash == p.hash for p, r in zip(rows, rows[1:]))
    assert await verify_audit_chain(stack.session_factory, TENANT, connector_activity_id)

    async with stack.session_factory() as session:  # tamper with the first event
        first = await session.get(AuditLogRow, rows[0].id)
        first.status = "tampered"
        await session.commit()
    assert not await verify_audit_chain(stack.session_factory, TENANT, connector_activity_id)


async def test_run_snapshot_keeps_config_but_never_secrets(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [], scopes=[SCOPE]))

    result = await stack.service.sync_source("jira")

    from uuid import UUID

    async with stack.session_factory() as session:
        snap = await session.get(RunSnapshotRow, UUID(result.connector_activity_id))
    assert snap.config == {"scopes": [SCOPE], "base_url": "https://x"}
    assert snap.config_hash


async def test_read_raw_tool_decrypts_a_landed_object(make_stack) -> None:
    from normalize_job import read_raw_object

    stack = make_stack(FakeConnector(SourceType.JIRA, [_doc(summary="visible in the demo")], scopes=[SCOPE]))
    await stack.service.sync_source("jira")
    [key] = stack.object_keys()

    assert await read_raw_object(stack.store, stack.keys, TENANT, key) == {"key": "ABC-1", "summary": "visible in the demo"}
    with pytest.raises(LookupError):
        await read_raw_object(stack.store, stack.keys, TENANT, "raw_data/nope")


def test_scope_id_is_key_safe_and_stable() -> None:
    assert scope_id("group/project") == "group/project"
    assert scope_id("ENG") == "ENG"
    hashed = scope_id('project = "A B" AND updated > -30d ORDER BY updated ASC')
    assert hashed.startswith("s-") and len(hashed) == 18 and hashed == scope_id('project = "A B" AND updated > -30d ORDER BY updated ASC')
    assert len(scope_id("x" * 5000)) == 18  # long scopes cannot push the key past the S3 limit


async def test_audit_writer_copes_with_details_that_are_not_json(make_stack) -> None:
    from datetime import UTC, datetime

    from usep.ingestion.ports.audit import AuditEvent

    stack = make_stack(FakeConnector(SourceType.JIRA, [], scopes=[SCOPE]))
    writer = SqlAuditWriter(stack.session_factory, TENANT, None, "test")

    await writer.record(
        AuditEvent(source="jira", action="sync", status="failed", at=datetime.now(UTC), details={"error": RuntimeError("boom"), "obj": object()})
    )

    assert await verify_audit_chain(stack.session_factory, TENANT, None)


async def test_objects_land_as_files_in_the_repo_folder_with_the_same_keys_as_s3(make_stack, tmp_path) -> None:
    from normalize_job import read_raw_object

    from usep.adapters.local_files.object_store import FileObjectStore

    stack = make_stack(FakeConnector(SourceType.JIRA, [_doc(summary="in a file")], scopes=[SCOPE]), FileObjectStore(tmp_path / "raw"))

    result = await stack.service.sync_source("jira")

    assert result.status == SyncStatus.SUCCESS
    [path] = [p for p in (tmp_path / "raw").rglob("*.json") if "_index" not in p.parts]  # the data file; its index marker is beside it
    key = path.relative_to(tmp_path / "raw").as_posix()
    assert key.startswith(f"raw_data/{TENANT}/none/") and key.endswith(".json")
    assert b"in a file" in path.read_bytes()  # a clean object is plain JSON on disk, as it is in S3
    assert await read_raw_object(stack.store, stack.keys, TENANT, key) == {"key": "ABC-1", "summary": "in a file"}
    assert stack.object_keys() == []  # nothing went to the (mocked) S3 bucket
