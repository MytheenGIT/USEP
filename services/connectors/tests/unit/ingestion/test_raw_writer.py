from __future__ import annotations

import json
from uuid import uuid4

import pytest
from tests.fakes.audit import InMemoryAudit
from tests.fakes.clock import FakeClock
from tests.fakes.event_bus import InMemoryEventBus
from tests.fakes.key_store import InMemoryKeyEncryption
from tests.fakes.object_store import InMemoryObjectStore
from tests.fakes.quarantine import InMemoryQuarantine

from usep.ingestion.raw.sealed import open_stored
from usep.ingestion.raw.writer import STORED_SECRET, EnvelopeError, RawPayloadWriter

TENANT = uuid4()
RUN = uuid4()


def _envelope(object_type: str = "issue", scope_id: str = "PROJ", checkpoint: str = "c1") -> dict:
    return {"_usep": {"object_type": object_type, "scope_id": scope_id, "checkpoint": checkpoint}}


def _writer():
    object_store = InMemoryObjectStore()
    event_bus = InMemoryEventBus()
    quarantine = InMemoryQuarantine()
    audit = InMemoryAudit()
    keys = InMemoryKeyEncryption()
    writer = RawPayloadWriter(
        object_store, keys, event_bus, quarantine, audit, FakeClock(), TENANT, RUN,
    )
    return writer, object_store, keys, event_bus, quarantine, audit


def _raw(object_store) -> dict:
    return {k: v for k, v in object_store.objects.items() if k.startswith("raw_data/") and "/_index/" not in k}


async def _read_back(keys, object_store) -> dict:
    [key] = list(_raw(object_store))
    return json.loads(await open_stored(object_store.objects[key], key, TENANT, keys))


@pytest.mark.asyncio
async def test_overlap_window_single_write_after_dedupe() -> None:
    writer, object_store, *_ = _writer()
    payload = {"summary": "Example", **_envelope()}
    ref1 = await writer.write("jira", "PROJ-1", payload)
    ref2 = await writer.write("jira", "PROJ-1", payload)
    assert ref1.outcome == "written" and ref1.object_key.startswith("raw_data/")
    assert ref2.outcome == "skipped_unchanged"
    assert ref2.object_key == ref1.object_key  # skipped_unchanged resolves to the same reference
    assert len(_raw(object_store)) == 1


@pytest.mark.asyncio
async def test_out_of_order_events_are_idempotent() -> None:
    writer, object_store, _, event_bus, *_ = _writer()
    payload = {"summary": "Example", **_envelope(object_type="commit", scope_id="grp/proj")}

    await writer.write("gitlab", "abc123", payload)
    await writer.write("gitlab", "abc123", payload)
    assert len(_raw(object_store)) == 1
    assert len(event_bus.published) == 1  # an unchanged object is announced once, not on every run


@pytest.mark.asyncio
async def test_schema_drift_quarantined_not_dropped() -> None:
    writer, object_store, _, event_bus, quarantine, audit = _writer()

    class NotJsonSerializable:
        pass

    ref = await writer.write("jira", "PROJ-2", {"bad": NotJsonSerializable(), **_envelope()})
    assert (ref.outcome, ref.reason) == ("quarantined", "Q-SCHEMA")
    assert quarantine.entries[0].record.reason_code == "Q-SCHEMA"
    assert object_store.objects == {}
    assert event_bus.published == []
    assert audit.entries[-1].status == "Q-SCHEMA"


@pytest.mark.asyncio
async def test_envelope_missing_is_rejected() -> None:
    writer, *_ = _writer()
    with pytest.raises(EnvelopeError):
        await writer.write("jira", "PROJ-9", {"summary": "no envelope"})


@pytest.mark.asyncio
async def test_envelope_incomplete_is_rejected() -> None:
    writer, *_ = _writer()
    with pytest.raises(EnvelopeError):
        await writer.write("jira", "PROJ-9", {"summary": "x", "_usep": {"object_type": "issue"}})


@pytest.mark.asyncio
async def test_metadata_only_change_does_not_create_a_new_version() -> None:
    """The _usep envelope is stripped before hashing, so a changed checkpoint
    alone is not a new content version."""
    writer, object_store, *_ = _writer()
    await writer.write("jira", "PROJ-1", {"summary": "same", **_envelope(checkpoint="c1")})
    await writer.write("jira", "PROJ-1", {"summary": "same", **_envelope(checkpoint="c2")})
    assert len(_raw(object_store)) == 1


@pytest.mark.asyncio
async def test_publish_reference_only_no_payload_bytes() -> None:
    writer, _, _, event_bus, *_ = _writer()
    await writer.write(
        "confluence",
        "123",
        {"title": "Doc", "body": "content", **_envelope(object_type="page", scope_id="SPACE")},
    )
    assert len(event_bus.published) == 1
    event = event_bus.published[0]
    from dataclasses import fields

    field_names = {f.name for f in fields(event)}
    assert field_names.isdisjoint({"raw_payload", "payload", "body", "content"})
    assert isinstance(event.object_key, str)
    assert isinstance(event.content_hash, str)
    assert event.checkpoint == "c1"


@pytest.mark.asyncio
async def test_pii_is_masked_before_the_write_and_the_card_number_is_never_stored() -> None:
    writer, object_store, _, event_bus, quarantine, audit = _writer()
    ref = await writer.write(
        "jira", "PROJ-3", {"summary": "Card on file: 4111 1111 1111 1111", **_envelope()}
    )
    assert ref.outcome == "written"
    [stored] = [v for k, v in object_store.objects.items() if k.startswith("raw_data/") and not k.count("/_index/")]
    assert b"4111" not in stored and b"[REDACTED:CARD]" in stored  # the readable copy omits the number
    assert quarantine.entries == []
    assert "4111" not in repr(audit.entries)


@pytest.mark.asyncio
async def test_source_version_and_acl_go_on_the_event_and_default_to_owners_only() -> None:
    writer, _, _, event_bus, *_ = _writer()
    envelope = _envelope()
    envelope["_usep"].update(source_version="2026-01-01T00:00:00Z", acl={"project_key": "ABC"})

    await writer.write("jira", "PROJ-1", {"summary": "s", **envelope})

    [event] = event_bus.published
    assert event.source_version == "2026-01-01T00:00:00Z"
    assert event.source_acl == {"project_key": "ABC"}
    assert event.acl_ref == "owners-only"  # LLD 4.4: unmapped permission is visible to owners only


@pytest.mark.asyncio
async def test_retry_after_a_failed_put_writes_the_object_and_it_decrypts() -> None:
    writer, object_store, keys, *_ = _writer()
    real_put = object_store.put

    async def failing_put(key: str, data: bytes) -> None:
        raise OSError("object store down")

    object_store.put = failing_put  # type: ignore[method-assign]
    first = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})
    assert first.outcome == "failed" and object_store.objects == {}

    object_store.put = real_put  # type: ignore[method-assign]
    second = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})

    assert second.outcome == "written"
    assert await _read_back(keys, object_store) == {"summary": "s"}


@pytest.mark.asyncio
async def test_a_failing_audit_sink_does_not_hide_a_failed_write() -> None:
    writer, _, object_store, _, _, audit = _writer()

    async def broken_put(key: str, data: bytes) -> None:
        raise OSError("down")

    async def broken_record(event) -> None:
        raise RuntimeError("audit down")

    object_store.put = broken_put  # type: ignore[method-assign]
    audit.record = broken_record  # type: ignore[method-assign]

    result = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})

    assert result.outcome == "failed"


@pytest.mark.asyncio
async def test_secret_payload_is_stored_marked_and_never_leaks_its_value() -> None:
    writer, object_store, _, event_bus, quarantine, audit = _writer()
    token = "glpat-" + "x" * 20
    ref = await writer.write("jira", "PROJ-4", {"summary": f"deploy with {token}", **_envelope()})
    assert (ref.outcome, ref.reason) == ("written", STORED_SECRET)
    assert len(_raw(object_store)) == 1
    assert len(event_bus.published) == 1
    assert quarantine.entries == []
    assert any(e.action == "object.secret_detected" for e in audit.entries)
    assert token not in repr(audit.entries)


@pytest.mark.asyncio
async def test_a_publish_that_failed_is_retried_on_the_next_write() -> None:
    writer, object_store, _, event_bus, *_ = _writer()
    real_publish = event_bus.publish_raw

    async def failing_publish(event) -> None:
        raise OSError("bus down")

    event_bus.publish_raw = failing_publish  # type: ignore[method-assign]
    first = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})
    assert first.outcome == "failed"

    event_bus.publish_raw = real_publish  # type: ignore[method-assign]
    second = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})
    assert second.outcome == "skipped_unchanged" and len(event_bus.published) == 1
