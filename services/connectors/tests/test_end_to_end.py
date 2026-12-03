"""Connector -> SyncService -> raw payload writer -> encrypted JSON file in S3 (mocked), with the SQL audit trail and
cursor on SQLite, and the real key wrapping."""

from __future__ import annotations

import os
from uuid import uuid4

import boto3
import pytest
from moto import mock_aws
from sqlalchemy import select

from common.event_publisher import LogEventPublisher
from common.source_document import SourceType
from common.sync_models import SyncStatus
from db.base import create_engine, create_session_factory, create_tables
from db.models import AuditLogRow
from db.ports_sql import ActivityCursorStore, SqlAuditWriter, verify_audit_chain
from sync_service import SyncService, scope_id
from tests.conftest import FakeConnector, make_source_document
from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.adapters.s3.object_store import S3ObjectStore
from usep.core.clock import SystemClock
from usep.ingestion.cursor.manager import CursorManager
from usep.ingestion.raw.envelope import open_envelope, parse
from usep.ingestion.raw.writer import RawPayloadWriter

TENANT = uuid4()
CARD = "4111 1111 1111 1111"


class Stack:
    def __init__(self, session_factory, s3, connector) -> None:
        self.session_factory = session_factory
        self.s3 = s3
        self.keys = LocalKeyEncryption(os.urandom(32))
        self.store = S3ObjectStore(s3, "raw")
        self.cursors: ActivityCursorStore | None = None
        stack = self

        def writer_factory(activity_id, audit, started_at, connector_id=None):
            return RawPayloadWriter(
                stack.store, stack.keys, LogEventPublisher(), audit, SystemClock(), TENANT, activity_id, started_at,
                connector_id=connector_id,
            )

        self.service = SyncService(
            connectors={"jira": connector},
            cursor_manager_factory=lambda store: (setattr(stack, "cursors", store), CursorManager(store, overlap_seconds=0))[1],
            writer_factory=writer_factory,
            audit_writer_factory=lambda trace_id: SqlAuditWriter(session_factory, TENANT, trace_id, "test"),
            tenant_id=TENANT,
        )

    def object_keys(self) -> list[str]:
        return [o["Key"] for o in self.s3.list_objects_v2(Bucket="raw").get("Contents", [])]


@pytest.fixture
async def make_stack(tmp_path):
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/ingest.db")
    await create_tables(engine)
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="raw")
        yield lambda connector: Stack(create_session_factory(engine), s3, connector)
    await engine.dispose()


async def test_document_lands_as_a_json_file_under_raw_data_and_decrypts_with_the_key_store(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [make_source_document()]))
    result = await stack.service.sync_source("jira")
    assert result.status == SyncStatus.SUCCESS

    (key,) = stack.object_keys()
    assert key.startswith("raw_data/jira/") and key.endswith(".json")  # no connector row here, so the source names the folder
    envelope = parse(stack.s3.get_object(Bucket="raw", Key=key)["Body"].read())
    data_key = await stack.keys.unwrap(TENANT, envelope.wrapped_key, envelope.kek_id)
    assert b"ABC-1" not in stack.s3.get_object(Bucket="raw", Key=key)["Body"].read()  # the file holds ciphertext only
    assert open_envelope(envelope, data_key, aad=key.encode("utf-8"))


async def test_a_second_run_writes_its_own_folder_with_the_same_content_hashes(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [make_source_document()]))
    await stack.service.sync_source("jira")
    first = sorted(stack.object_keys())
    await stack.service.sync_source("jira")
    second = sorted(stack.object_keys())
    assert len(second) == 2 * len(first)
    assert {k.split("/")[-1] for k in first} == {k.split("/")[-1] for k in second}  # same file names: same content


async def test_personal_data_is_quarantined_not_stored_and_is_logged(make_stack) -> None:
    doc = make_source_document()
    doc.raw_payload = {"key": "ABC-1", "description": f"card on file {CARD}"}
    stack = make_stack(FakeConnector(SourceType.JIRA, [doc]))
    await stack.service.sync_source("jira")
    assert stack.object_keys() == []
    async with stack.session_factory() as session:
        actions = [r.details for r in (await session.scalars(select(AuditLogRow))).all()]
    assert any("object.quarantined" in d and "Q-PII" in d for d in actions)
    assert all(CARD not in d for d in actions)


async def test_every_run_has_a_verifiable_hash_chained_audit_trail(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [make_source_document()]))
    await stack.service.sync_source("jira")
    async with stack.session_factory() as session:
        traces = {r.trace_id for r in (await session.scalars(select(AuditLogRow))).all() if r.trace_id}
    assert len(traces) == 1
    (trace,) = traces
    assert await verify_audit_chain(stack.session_factory, TENANT, trace)


async def test_the_cursor_is_kept_for_the_next_delta_run(make_stack) -> None:
    stack = make_stack(FakeConnector(SourceType.JIRA, [make_source_document()]))
    await stack.service.sync_source("jira")
    assert stack.cursors is not None and stack.cursors.snapshot()


def test_scope_id_is_key_safe_and_stable() -> None:
    assert scope_id("PROJ") == "PROJ"
    long_query = 'project = "A B" AND status != Done ' * 10
    assert scope_id(long_query) == scope_id(long_query)
    assert "/" not in scope_id(long_query) and " " not in scope_id(long_query) and len(scope_id(long_query)) < 40
