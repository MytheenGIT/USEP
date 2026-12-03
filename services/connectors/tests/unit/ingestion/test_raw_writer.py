from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from tests.fakes.audit import InMemoryAudit
from tests.fakes.clock import FakeClock
from tests.fakes.event_bus import InMemoryEventBus
from tests.fakes.key_store import InMemoryKeyEncryption
from tests.fakes.object_store import InMemoryObjectStore

from usep.ingestion.raw.envelope import open_envelope, parse
from usep.ingestion.raw.writer import STORED_SECRET, EnvelopeError, Outcome, RawPayloadWriter

TENANT = uuid4()
ACTIVITY = uuid4()
CONNECTOR = uuid4()
RUN_AT = datetime(2026, 12, 3, 18, 37, 41, tzinfo=UTC)
TOKEN = "glpat-" + "t" * 20  # synthetic, shaped like a GitLab token
CARD = "4111 1111 1111 1111"  # the published test card number


def _writer():
    store, keys, bus, audit = InMemoryObjectStore(), InMemoryKeyEncryption(), InMemoryEventBus(), InMemoryAudit()
    writer = RawPayloadWriter(
        store, keys, bus, audit, FakeClock(), TENANT, ACTIVITY, RUN_AT, connector_id=CONNECTOR,
    )
    return writer, store, keys, audit


def _payload(object_id: str = "PROJ-1", text: str = "Example", object_type: str = "issue") -> dict:
    return {"summary": text, "_usep": {"object_type": object_type, "scope_id": "PROJ", "checkpoint": "c1"}}


@pytest.mark.asyncio
async def test_each_object_is_one_json_file_under_the_connector_activity_and_run_datetime() -> None:
    writer, store, keys, _ = _writer()
    result = await writer.write("jira", "PROJ-1", _payload())
    assert result.outcome == Outcome.WRITTEN
    assert result.object_key.startswith(f"raw_data/{CONNECTOR}/{ACTIVITY}/2026-12-03T18-37-41Z/issue-")
    assert result.object_key.endswith(".json")

    blob = await store.get(result.object_key)
    envelope = parse(blob)  # the stored file is JSON
    data_key = await keys.unwrap(TENANT, envelope.wrapped_key, envelope.kek_id)
    plaintext = json.loads(open_envelope(envelope, data_key, aad=result.object_key.encode()))
    assert plaintext == {"summary": "Example"}  # the envelope key is stripped before hashing and storing
    assert b"Example" not in blob


@pytest.mark.asyncio
async def test_the_same_object_twice_in_one_run_is_written_once() -> None:
    writer, store, *_ = _writer()
    first = await writer.write("jira", "PROJ-1", _payload())
    second = await writer.write("jira", "PROJ-1", _payload())
    assert (first.outcome, second.outcome) == (Outcome.WRITTEN, Outcome.SKIPPED_UNCHANGED)
    assert len(store.objects) == 1
    assert writer.digests == [writer.digests[0]]  # one content hash for the run


@pytest.mark.asyncio
async def test_a_secret_is_stored_encrypted_and_flagged_for_masking() -> None:
    writer, store, *_ = _writer()
    result = await writer.write("gitlab", "1!1", _payload(text=f"token {TOKEN}"))
    assert (result.outcome, result.reason) == (Outcome.WRITTEN, STORED_SECRET)
    assert result.object_key in store.objects


@pytest.mark.asyncio
async def test_restricted_personal_data_is_not_stored_only_logged() -> None:
    writer, store, _, audit = _writer()
    result = await writer.write("jira", "PROJ-9", _payload(text=f"card {CARD}"))
    assert (result.outcome, result.reason) == (Outcome.QUARANTINED, "Q-PII")
    assert store.objects == {}
    assert any(event.action == "object.quarantined" for event in audit.entries)


@pytest.mark.asyncio
async def test_a_payload_without_the_envelope_is_a_caller_error() -> None:
    writer, *_ = _writer()
    with pytest.raises(EnvelopeError):
        await writer.write("jira", "PROJ-1", {"summary": "no envelope"})
