from __future__ import annotations

import datetime as dt
import logging
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from tests.fakes.audit import InMemoryAudit
from tests.fakes.clock import FakeClock
from tests.fakes.event_bus import InMemoryEventBus
from tests.fakes.key_store import InMemoryKeyEncryption
from tests.fakes.object_store import InMemoryObjectStore
from tests.fakes.quarantine import InMemoryQuarantine
from tests.fakes.raw_index import InMemoryRawIndex

from usep.core.errors import UsepError
from usep.core.ids import new_id
from usep.ingestion.domain.raw_object import RawObjectRef, canonicalize, content_hash, object_key
from usep.ingestion.ports.audit import AuditEvent
from usep.ingestion.raw.crypto import decrypt, encrypt, generate_data_key, pack, unpack
from usep.ingestion.raw.writer import EnvelopeError, RawPayloadWriter, _extract_envelope

TENANT = uuid4()
RUN = uuid4()


def _envelope(object_type: str = "issue", scope_id: str = "PROJ", checkpoint: str = "c1") -> dict:
    return {"_usep": {"object_type": object_type, "scope_id": scope_id, "checkpoint": checkpoint}}


def _writer() -> tuple[
    RawPayloadWriter,
    InMemoryRawIndex,
    InMemoryObjectStore,
    InMemoryEventBus,
    InMemoryQuarantine,
    InMemoryAudit,
]:
    raw_index = InMemoryRawIndex()
    object_store = InMemoryObjectStore()
    event_bus = InMemoryEventBus()
    quarantine = InMemoryQuarantine()
    audit = InMemoryAudit()
    writer = RawPayloadWriter(
        raw_index,
        object_store,
        InMemoryKeyEncryption(),
        event_bus,
        quarantine,
        audit,
        FakeClock(),
        TENANT,
        RUN,
    )
    return writer, raw_index, object_store, event_bus, quarantine, audit


@pytest.mark.asyncio
async def test_overlap_window_single_write_after_dedupe() -> None:
    writer, raw_index, *_ = _writer()
    payload = {"summary": "Example", **_envelope()}
    ref1 = await writer.write("jira", "PROJ-1", payload)
    ref2 = await writer.write("jira", "PROJ-1", payload)
    assert ref1.startswith("raw/")
    assert ref2 == ref1  # skipped_unchanged resolves to the same reference
    assert len(raw_index.all_refs()) == 1


@pytest.mark.asyncio
async def test_out_of_order_events_are_idempotent() -> None:
    writer, raw_index, _, event_bus, *_ = _writer()
    payload = {"summary": "Example", **_envelope(object_type="commit", scope_id="grp/proj")}

    await writer.write("gitlab", "abc123", payload)
    await writer.write("gitlab", "abc123", payload)
    assert len(raw_index.all_refs()) == 1
    assert len(event_bus.published) == 1  # same event_id both times; not duplicated


@pytest.mark.asyncio
async def test_schema_drift_quarantined_not_dropped() -> None:
    writer, _, object_store, event_bus, quarantine, audit = _writer()

    class NotJsonSerializable:
        pass

    ref = await writer.write("jira", "PROJ-2", {"bad": NotJsonSerializable(), **_envelope()})
    assert ref.startswith("quarantined://Q-SCHEMA")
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
    writer, raw_index, *_ = _writer()
    await writer.write("jira", "PROJ-1", {"summary": "same", **_envelope(checkpoint="c1")})
    await writer.write("jira", "PROJ-1", {"summary": "same", **_envelope(checkpoint="c2")})
    assert len(raw_index.all_refs()) == 1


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
async def test_pii_payload_quarantined_before_any_write() -> None:
    writer, raw_index, object_store, event_bus, quarantine, audit = _writer()
    ref = await writer.write(
        "jira", "PROJ-3", {"summary": "Card on file: 4111 1111 1111 1111", **_envelope()}
    )
    assert ref.startswith("quarantined://Q-PII")
    assert raw_index.all_refs() == []
    assert object_store.objects == {}
    assert event_bus.published == []
    assert quarantine.entries[0].record.detector_counts == {"Q-PII": 1}
    assert "4111" not in repr(audit.entries)
    assert "4111" not in repr(quarantine.entries)


@pytest.mark.asyncio
async def test_distinct_objects_get_distinct_event_ids() -> None:
    writer, _, _, event_bus, *_ = _writer()
    payload1 = {"summary": "v1", **_envelope()}
    payload2 = {"summary": "v2", **_envelope()}

    await writer.write("jira", "PROJ-1", payload1)
    await writer.write("jira", "PROJ-2", payload2)
    assert len(event_bus.published) == 2
    assert event_bus.published[0].event_id != event_bus.published[1].event_id


@pytest.mark.asyncio
async def test_retry_reuses_event_id_and_publishes_once() -> None:
    writer, raw_index, _, event_bus, *_ = _writer()
    payload = {"summary": "v1", **_envelope()}

    event_bus.fail_next = True
    await writer.write("jira", "PROJ-1", payload)
    first_event_id = raw_index.all_refs()[0].event_id

    event_bus.fail_next = False
    await writer.write("jira", "PROJ-1", payload)
    assert len(event_bus.published) == 1
    assert event_bus.published[0].event_id == first_event_id


@pytest.mark.asyncio
async def test_event_id_is_uuid_v7() -> None:
    writer, raw_index, *_ = _writer()
    await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})
    event_id = raw_index.all_refs()[0].event_id
    assert event_id.version == 7


class _FindMissesOnce(InMemoryRawIndex):
    """Simulates the race window: the first `find()` sees no row even though another
    writer has already inserted one."""

    def __init__(self) -> None:
        super().__init__()
        self._find_called = False

    async def find(
        self,
        tenant_id: UUID,
        source: str,
        scope_id: str,
        object_type: str,
        object_id: str,
        content_hash: str,
    ) -> RawObjectRef | None:
        if not self._find_called:
            self._find_called = True
            return None
        return await super().find(tenant_id, source, scope_id, object_type, object_id, content_hash)


async def _lost_race() -> tuple[
    RawPayloadWriter, InMemoryObjectStore, InMemoryEventBus, RawObjectRef, bytes, bytes
]:
    """A writer that loses the insert race to a writer whose row and ciphertext already exist."""
    raw_index = _FindMissesOnce()
    object_store = InMemoryObjectStore()
    key_store = InMemoryKeyEncryption()
    event_bus = InMemoryEventBus()
    writer = RawPayloadWriter(
        raw_index,
        object_store,
        key_store,
        event_bus,
        InMemoryQuarantine(),
        InMemoryAudit(),
        FakeClock(),
        TENANT,
        RUN,
    )
    payload = {"summary": "v1", **_envelope()}
    stripped, envelope = _extract_envelope(payload)
    object_type, scope_id = envelope.object_type, envelope.scope_id
    canonical = canonicalize(stripped)
    digest = content_hash(canonical)
    key = object_key(TENANT, "jira", scope_id, object_type, "PROJ-1", digest)
    aad = key.encode("utf-8") + str(TENANT).encode("utf-8")

    winner_key = generate_data_key()
    wrapped, kek_id = await key_store.wrap(TENANT, winner_key)
    object_store.objects[key] = pack(encrypt(canonical, winner_key, aad=aad))
    winner_row = RawObjectRef(
        tenant_id=TENANT,
        source="jira",
        object_type=object_type,
        object_id="PROJ-1",
        content_hash=digest,
        scope_id=scope_id,
        object_key=key,
        byte_size=len(canonical),
        run_id=RUN,
        imported_at=dt.datetime.now(dt.UTC),
        published_at=None,
        wrapped_dek=wrapped,
        kek_id=kek_id,
        event_id=new_id(),
    )
    raw_index._rows[(TENANT, "jira", scope_id, object_type, "PROJ-1", digest)] = winner_row
    return writer, object_store, event_bus, winner_row, winner_key, aad


@pytest.mark.asyncio
async def test_race_publishes_the_stored_event_id() -> None:
    writer, _, event_bus, winner_row, _, _ = await _lost_race()

    result = await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})

    assert result.startswith("raw/")
    assert event_bus.published[0].event_id == winner_row.event_id


@pytest.mark.asyncio
async def test_race_loser_leaves_ciphertext_readable_with_the_stored_key() -> None:
    writer, object_store, _, winner_row, winner_key, aad = await _lost_race()

    await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})

    stored = unpack(object_store.objects[winner_row.object_key])
    assert decrypt(stored, winner_key, aad=aad) == canonicalize({"summary": "v1"})


@pytest.mark.asyncio
async def test_object_restored_after_tombstone_is_readable_and_published_again() -> None:
    raw_index, object_store, key_store = InMemoryRawIndex(), InMemoryObjectStore(), InMemoryKeyEncryption()
    event_bus = InMemoryEventBus()
    writer = RawPayloadWriter(
        raw_index,
        object_store,
        key_store,
        event_bus,
        InMemoryQuarantine(),
        InMemoryAudit(),
        FakeClock(),
        TENANT,
        RUN,
    )
    payload = {"summary": "v1", **_envelope()}
    await writer.write("jira", "PROJ-1", payload)
    await raw_index.tombstone(raw_index.all_refs()[0], at=dt.datetime.now(dt.UTC))

    await writer.write("jira", "PROJ-1", payload)

    row = raw_index.all_refs()[0]
    assert row.tombstoned_at is None
    assert row.wrapped_dek is not None
    data_key = await key_store.unwrap(TENANT, row.wrapped_dek, row.kek_id)
    aad = row.object_key.encode("utf-8") + str(TENANT).encode("utf-8")
    assert decrypt(unpack(object_store.objects[row.object_key]), data_key, aad=aad) == canonicalize(
        {"summary": "v1"}
    )
    assert len(event_bus.published) == 2
    assert event_bus.published[0].event_id != event_bus.published[1].event_id


class _FirstFindSeesStaleRow(InMemoryRawIndex):
    """The first `find()` returns a row as it was before another writer changed it."""

    def __init__(self) -> None:
        super().__init__()
        self.stale_row: RawObjectRef | None = None

    async def find(
        self,
        tenant_id: UUID,
        source: str,
        scope_id: str,
        object_type: str,
        object_id: str,
        content_hash: str,
    ) -> RawObjectRef | None:
        if self.stale_row is not None:
            row, self.stale_row = self.stale_row, None
            return row
        return await super().find(tenant_id, source, scope_id, object_type, object_id, content_hash)


@pytest.mark.asyncio
async def test_restore_race_loser_leaves_ciphertext_readable_with_the_stored_key() -> None:
    raw_index, object_store, key_store = (
        _FirstFindSeesStaleRow(),
        InMemoryObjectStore(),
        InMemoryKeyEncryption(),
    )
    writer = RawPayloadWriter(
        raw_index,
        object_store,
        key_store,
        InMemoryEventBus(),
        InMemoryQuarantine(),
        InMemoryAudit(),
        FakeClock(),
        TENANT,
        RUN,
    )
    payload = {"summary": "v1", **_envelope()}
    await writer.write("jira", "PROJ-1", payload)
    await raw_index.tombstone(raw_index.all_refs()[0], at=dt.datetime.now(dt.UTC))
    tombstoned = raw_index.all_refs()[0]
    raw_index.stale_row = tombstoned  # our writer sees the tombstoned row...

    # ...but another writer revives it first, with its own key and ciphertext.
    winner_key = generate_data_key()
    aad = tombstoned.object_key.encode("utf-8") + str(TENANT).encode("utf-8")
    wrapped, kek_id = await key_store.wrap(TENANT, winner_key)
    object_store.objects[tombstoned.object_key] = pack(
        encrypt(canonicalize({"summary": "v1"}), winner_key, aad=aad)
    )
    await raw_index.revive(
        replace(tombstoned, wrapped_dek=wrapped, kek_id=kek_id, event_id=new_id(), tombstoned_at=None)
    )

    await writer.write("jira", "PROJ-1", payload)

    stored = raw_index.all_refs()[0]
    assert stored.wrapped_dek == wrapped
    blob = unpack(object_store.objects[stored.object_key])
    assert decrypt(blob, winner_key, aad=aad) == canonicalize({"summary": "v1"})


def _row_key(row: RawObjectRef) -> tuple:
    return (row.tenant_id, row.source, row.scope_id, row.object_type, row.object_id, row.content_hash)


@pytest.mark.asyncio
async def test_a_row_tombstoned_between_lookup_and_insert_is_created_again() -> None:
    writer, object_store, event_bus, winner_row, _, _ = await _lost_race()
    raw_index = writer._raw_index  # type: ignore[attr-defined]
    raw_index._rows[_row_key(winner_row)] = replace(
        winner_row, wrapped_dek=None, tombstoned_at=dt.datetime.now(dt.UTC)
    )

    result = await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})

    stored = raw_index.all_refs()[0]
    assert result.startswith("raw/")
    assert stored.tombstoned_at is None
    assert stored.wrapped_dek is not None
    assert len(event_bus.published) == 1
    assert object_store.objects[stored.object_key]


@pytest.mark.asyncio
async def test_a_live_row_with_no_wrapped_key_is_a_storage_error_not_a_crash() -> None:
    writer, _, event_bus, winner_row, _, _ = await _lost_race()
    writer._raw_index._rows[_row_key(winner_row)] = replace(winner_row, wrapped_dek=None)  # type: ignore[attr-defined]

    result = await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})

    assert result == "failed://RawStorageError"
    assert event_bus.published == []


@pytest.mark.parametrize("bad_value", [5, "", None, ["issue"]])
def test_envelope_field_must_be_a_non_empty_string(bad_value: object) -> None:
    payload = {"summary": "v1", "_usep": {"object_type": bad_value, "scope_id": "PROJ", "checkpoint": "c1"}}

    with pytest.raises(EnvelopeError, match="object_type"):
        _extract_envelope(payload)


def test_envelope_error_is_a_usep_error_and_a_value_error() -> None:
    assert issubclass(EnvelopeError, UsepError)
    assert issubclass(EnvelopeError, ValueError)


class _AuditDownOnFailures(InMemoryAudit):
    async def record(self, event: AuditEvent) -> None:
        if event.status == "failed":
            raise ConnectionError("audit store unreachable")
        await super().record(event)


_ECHOED_SECRET = "secret glpat-abcdefghijklmnopqrstuvwxyz"  # SYNTHETIC


class _BrokenObjectStore(InMemoryObjectStore):
    async def put(self, key: str, content: bytes) -> None:
        raise RuntimeError(f"storage said: {_ECHOED_SECRET}")


def _failing_writer(audit: InMemoryAudit) -> RawPayloadWriter:
    return RawPayloadWriter(
        InMemoryRawIndex(),
        _BrokenObjectStore(),
        InMemoryKeyEncryption(),
        InMemoryEventBus(),
        InMemoryQuarantine(),
        audit,
        FakeClock(),
        TENANT,
        RUN,
    )


@pytest.mark.asyncio
async def test_storage_failure_is_logged_with_type_and_frames_but_not_the_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer = _failing_writer(InMemoryAudit())

    with caplog.at_level(logging.ERROR, logger="usep.ingestion.raw.writer"):
        result = await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})

    assert result == "failed://RuntimeError"
    record = next(r for r in caplog.records if r.getMessage() == "raw object write failed")
    assert record.exception_type == "RuntimeError"  # type: ignore[attr-defined]
    assert "put" in record.frames  # type: ignore[attr-defined]
    assert "glpat" not in caplog.text
    assert "glpat" not in record.frames  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_audit_outage_does_not_turn_a_failed_write_into_a_raised_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer = _failing_writer(_AuditDownOnFailures())

    with caplog.at_level(logging.ERROR, logger="usep.ingestion.raw.writer"):
        result = await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})

    assert result == "failed://RuntimeError"
    assert "audit record failed after the outcome was decided" in caplog.text


@pytest.mark.asyncio
async def test_audit_outage_does_not_replace_the_envelope_error() -> None:
    writer = _failing_writer(_AuditDownOnFailures())

    with pytest.raises(EnvelopeError):
        await writer.write("jira", "PROJ-1", {"summary": "no envelope"})


def _payload_with_version(version: object) -> dict:
    envelope = _envelope()
    envelope["_usep"]["source_version"] = version
    return {"summary": "v1", **envelope}


@pytest.mark.asyncio
async def test_source_version_from_the_envelope_is_stored_on_the_row() -> None:
    writer, raw_index, *_ = _writer()

    await writer.write("jira", "PROJ-1", _payload_with_version("2026-01-01T10:00:00Z"))

    assert raw_index.all_refs()[0].source_version == "2026-01-01T10:00:00Z"


@pytest.mark.asyncio
async def test_source_version_is_updated_when_only_the_version_changed() -> None:
    writer, raw_index, _, event_bus, *_ = _writer()
    await writer.write("jira", "PROJ-1", _payload_with_version("v1"))

    await writer.write("jira", "PROJ-1", _payload_with_version("v2"))

    assert raw_index.all_refs()[0].source_version == "v2"
    assert len(event_bus.published) == 1


@pytest.mark.parametrize("bad_version", ["", 5, ["v1"]])
def test_source_version_must_be_a_non_empty_string_when_given(bad_version: object) -> None:
    with pytest.raises(EnvelopeError, match="source_version"):
        _extract_envelope(_payload_with_version(bad_version))


@pytest.mark.parametrize(("source", "object_id"), [("", "PROJ-1"), ("jira", "")])
@pytest.mark.asyncio
async def test_empty_source_or_object_id_is_a_caller_error(source: str, object_id: str) -> None:
    writer, *_ = _writer()

    with pytest.raises(EnvelopeError, match="non-empty"):
        await writer.write(source, object_id, {"summary": "v1", **_envelope()})


@pytest.mark.asyncio
async def test_quarantine_is_logged_with_reason_and_counts_but_never_the_matched_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer, *_ = _writer()
    card = "4111 1111 1111 1111"  # SYNTHETIC industry-standard test card number

    with caplog.at_level(logging.WARNING, logger="usep.ingestion.raw.writer"):
        await writer.write("jira", "PROJ-1", {"summary": f"card {card}", **_envelope()})

    record = next(r for r in caplog.records if r.getMessage() == "object quarantined")
    assert record.reason_code == "Q-PII"  # type: ignore[attr-defined]
    assert record.counts == {"Q-PII": 1}  # type: ignore[attr-defined]
    assert "4111" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, ["a"], "text", 5])
async def test_payload_that_is_not_a_mapping_is_rejected_and_audited(payload: object) -> None:
    writer, _, _, _, _, audit = _writer()

    with pytest.raises(EnvelopeError, match="mapping"):
        await writer.write("jira", "PROJ-1", payload)  # type: ignore[arg-type]

    assert [entry.action for entry in audit.entries] == ["object.rejected"]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [float("nan"), float("inf")])
async def test_payload_with_nan_or_infinity_is_quarantined_as_a_schema_error(value: float) -> None:
    writer, raw_index, object_store, event_bus, quarantine, _ = _writer()

    result = await writer.write("jira", "PROJ-1", {"score": value, **_envelope()})

    assert result == "quarantined://Q-SCHEMA"
    assert [entry.record.reason_code for entry in quarantine.entries] == ["Q-SCHEMA"]
    assert raw_index.all_refs() == []
    assert object_store.objects == {}
    assert event_bus.published == []


def _envelope_in(scope_id: str) -> dict:
    return _envelope(scope_id=scope_id)


@pytest.mark.asyncio
async def test_the_same_content_in_another_scope_is_stored_there_too() -> None:
    writer, raw_index, object_store, event_bus, *_ = _writer()
    await writer.write("gitlab", "issue-5", {"summary": "same", **_envelope_in("group/a")})

    result = await writer.write("gitlab", "issue-5", {"summary": "same", **_envelope_in("group/b")})

    assert result.startswith("raw/")
    assert {row.scope_id for row in raw_index.all_refs()} == {"group/a", "group/b"}
    assert len(object_store.objects) == 2
    assert len(event_bus.published) == 2


@pytest.mark.asyncio
async def test_content_that_goes_back_to_an_earlier_version_is_announced_again() -> None:
    clock = FakeClock()
    raw_index, event_bus = InMemoryRawIndex(), InMemoryEventBus()
    writer = RawPayloadWriter(
        raw_index,
        InMemoryObjectStore(),
        InMemoryKeyEncryption(),
        event_bus,
        InMemoryQuarantine(),
        InMemoryAudit(),
        clock,
        TENANT,
        RUN,
    )
    version_a = {"summary": "A", **_envelope()}
    version_b = {"summary": "B", **_envelope()}
    for payload in (version_a, version_b, version_a):
        await writer.write("jira", "PROJ-1", payload)
        clock.advance(1.0)

    latest = await raw_index.find_latest(TENANT, "jira", "PROJ", "issue", "PROJ-1")

    assert len(event_bus.published) == 3
    assert event_bus.published[0].content_hash == event_bus.published[2].content_hash
    assert event_bus.published[0].event_id != event_bus.published[2].event_id
    assert latest is not None
    assert latest.content_hash == event_bus.published[2].content_hash


@pytest.mark.asyncio
async def test_writing_the_newest_version_again_is_still_skipped() -> None:
    writer, raw_index, _, event_bus, *_ = _writer()
    payload = {"summary": "A", **_envelope()}
    await writer.write("jira", "PROJ-1", payload)
    await writer.write("jira", "PROJ-1", {"summary": "B", **_envelope()})

    await writer.write("jira", "PROJ-1", {"summary": "B", **_envelope()})

    assert len(event_bus.published) == 2
    assert len(raw_index.all_refs()) == 2


@pytest.mark.asyncio
async def test_reverted_content_also_takes_the_sources_new_version() -> None:
    clock = FakeClock()
    raw_index = InMemoryRawIndex()
    writer = RawPayloadWriter(
        raw_index,
        InMemoryObjectStore(),
        InMemoryKeyEncryption(),
        InMemoryEventBus(),
        InMemoryQuarantine(),
        InMemoryAudit(),
        clock,
        TENANT,
        RUN,
    )
    for summary, version in (("A", "v1"), ("B", "v2"), ("A", "v3")):
        payload = {"summary": summary, "_usep": {**_envelope()["_usep"], "source_version": version}}
        await writer.write("jira", "PROJ-1", payload)
        clock.advance(1.0)

    latest = await raw_index.find_latest(TENANT, "jira", "PROJ", "issue", "PROJ-1")

    assert latest is not None
    assert latest.source_version == "v3"


@pytest.mark.asyncio
async def test_the_same_bad_object_quarantined_again_adds_no_second_entry() -> None:
    writer, _, _, _, quarantine, audit = _writer()
    payload = {"note": f"token glpat-{'a' * 20}", **_envelope()}  # SYNTHETIC

    for _ in range(3):
        await writer.write("jira", "PROJ-1", payload)

    assert len(quarantine.entries) == 1
    assert [entry.action for entry in audit.entries] == ["object.quarantined"] * 3


class _AuditAlwaysDown(InMemoryAudit):
    async def record(self, event: AuditEvent) -> None:
        raise ConnectionError("audit store unreachable")


@pytest.mark.asyncio
async def test_audit_outage_after_a_successful_write_does_not_turn_it_into_a_failure() -> None:
    event_bus = InMemoryEventBus()
    writer = RawPayloadWriter(
        InMemoryRawIndex(),
        InMemoryObjectStore(),
        InMemoryKeyEncryption(),
        event_bus,
        InMemoryQuarantine(),
        _AuditAlwaysDown(),
        FakeClock(),
        TENANT,
        RUN,
    )

    written = await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})
    quarantined = await writer.write(
        "jira", "PROJ-2", {"note": f"glpat-{'a' * 20}", **_envelope()}
    )  # SYNTHETIC

    assert not written.startswith("failed://")
    assert quarantined.startswith("quarantined://")
    assert len(event_bus.published) == 1


@pytest.mark.asyncio
async def test_an_unpublished_older_version_is_made_newest_again_when_content_reverts() -> None:
    clock = FakeClock()
    raw_index = InMemoryRawIndex()
    event_bus = InMemoryEventBus()
    writer = RawPayloadWriter(
        raw_index,
        InMemoryObjectStore(),
        InMemoryKeyEncryption(),
        event_bus,
        InMemoryQuarantine(),
        InMemoryAudit(),
        clock,
        TENANT,
        RUN,
    )
    await writer.write("jira", "PROJ-1", {"summary": "A", **_envelope()})
    clock.advance(1.0)
    await writer.write("jira", "PROJ-1", {"summary": "B", **_envelope()})
    clock.advance(1.0)
    older = next(
        r for r in raw_index.all_refs() if r.imported_at == min(x.imported_at for x in raw_index.all_refs())
    )
    raw_index._rows[  # type: ignore[attr-defined]
        raw_index._key(  # type: ignore[attr-defined]
            older.tenant_id,
            older.source,
            older.scope_id,
            older.object_type,
            older.object_id,
            older.content_hash,
        )
    ] = replace(older, published_at=None)

    await writer.write("jira", "PROJ-1", {"summary": "A", **_envelope()})

    latest = await raw_index.find_latest(TENANT, "jira", "PROJ", "issue", "PROJ-1")
    assert latest is not None
    assert latest.content_hash == older.content_hash
    assert latest.published_at is not None


@pytest.mark.asyncio
async def test_a_failed_blob_put_is_repaired_before_the_retry_publishes() -> None:
    writer, _, object_store, event_bus, _, _ = _writer()
    real_put = object_store.put
    calls = {"n": 0}

    async def flaky_put(key: str, data: bytes) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("store down")
        await real_put(key, data)

    object_store.put = flaky_put  # type: ignore[method-assign]
    first = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})
    assert first.startswith("failed://")

    second = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})

    assert not second.startswith("failed://")
    assert await object_store.exists(second)  # the blob exists before its reference is published
    assert len(event_bus.published) == 1


@pytest.mark.asyncio
async def test_a_failed_revive_put_never_publishes_the_stale_blob() -> None:
    raw_index, object_store, key_store = InMemoryRawIndex(), InMemoryObjectStore(), InMemoryKeyEncryption()
    event_bus = InMemoryEventBus()
    writer = RawPayloadWriter(
        raw_index,
        object_store,
        key_store,
        event_bus,
        InMemoryQuarantine(),
        InMemoryAudit(),
        FakeClock(),
        TENANT,
        RUN,
    )
    payload = {"summary": "v1", **_envelope()}
    await writer.write("jira", "PROJ-1", payload)
    await raw_index.tombstone(raw_index.all_refs()[0], at=dt.datetime.now(dt.UTC))
    real_put = object_store.put
    calls = {"n": 0}

    async def flaky_put(key: str, data: bytes) -> None:
        calls["n"] += 1
        if calls["n"] == 1:  # the put that revives the object fails, leaving the old ciphertext in place
            raise OSError("store down")
        await real_put(key, data)

    object_store.put = flaky_put  # type: ignore[method-assign]
    first = await writer.write("jira", "PROJ-1", payload)
    assert first.startswith("failed://")

    second = await writer.write("jira", "PROJ-1", payload)

    assert not second.startswith("failed://")
    row = raw_index.all_refs()[0]
    data_key = await key_store.unwrap(TENANT, row.wrapped_dek, row.kek_id)
    aad = row.object_key.encode("utf-8") + str(TENANT).encode("utf-8")
    assert decrypt(unpack(object_store.objects[row.object_key]), data_key, aad=aad) == canonicalize(
        {"summary": "v1"}
    )  # the published reference decrypts with the row's key


def test_each_write_result_maps_back_to_its_outcome() -> None:
    from usep.ingestion.domain.outcome import Outcome
    from usep.ingestion.raw.writer import outcome_of

    assert outcome_of("failed://RawStorageError") == Outcome.FAILED
    assert outcome_of("quarantined://Q-PII") == Outcome.QUARANTINED
    assert outcome_of("raw/t/jira/PROJ/issue/PROJ-1/abc.json") == Outcome.WRITTEN


@pytest.mark.asyncio
async def test_a_race_loser_on_an_already_published_row_is_a_skip_not_a_failure() -> None:
    raw_index = _FindMissesOnce()
    object_store, key_store, event_bus = InMemoryObjectStore(), InMemoryKeyEncryption(), InMemoryEventBus()
    writer = RawPayloadWriter(
        raw_index,
        object_store,
        key_store,
        event_bus,
        InMemoryQuarantine(),
        InMemoryAudit(),
        FakeClock(),
        TENANT,
        RUN,
    )
    payload = {"summary": "s", **_envelope()}
    assert not (await writer.write("jira", "PROJ-1", payload)).startswith("failed://")

    raw_index._find_called = False  # the next lookup misses, as if the winning writer were not yet visible
    second = await writer.write("jira", "PROJ-1", payload)

    assert not second.startswith("failed://")
    assert len(event_bus.published) == 1  # published once


@pytest.mark.asyncio
async def test_the_published_event_defaults_to_owners_only_and_carries_the_source_acl() -> None:
    writer, _, _, event_bus, _, _ = _writer()
    envelope = _envelope()
    envelope["_usep"]["acl"] = {"project_role": "developer"}

    await writer.write("jira", "PROJ-1", {"summary": "s", **envelope})

    (event,) = event_bus.published
    assert event.acl_ref == "owners-only"
    assert event.source_acl == {"project_role": "developer"}


@pytest.mark.asyncio
async def test_small_numbers_booleans_and_nulls_under_secret_named_keys_are_not_quarantined() -> None:
    writer, _, _, event_bus, _, _ = _writer()
    payload = {"summary": "s", "has_password": False, "client_secret": None, "page": 42}

    result = await writer.write("jira", "PROJ-1", {**payload, **_envelope()})

    assert not result.startswith("quarantined://")
    assert len(event_bus.published) == 1


@pytest.mark.asyncio
async def test_a_card_number_sent_as_an_integer_is_quarantined() -> None:
    writer, _, _, event_bus, _, _ = _writer()
    payload = {"summary": "s", "card_number": 4111111111111111}  # SYNTHETIC test card number

    result = await writer.write("jira", "PROJ-1", {**payload, **_envelope()})

    assert result.startswith("quarantined://")
    assert event_bus.published == []


@pytest.mark.asyncio
async def test_a_secret_in_the_source_acl_quarantines_the_object() -> None:
    writer, _, _, event_bus, _, _ = _writer()
    envelope = _envelope()
    envelope["_usep"]["acl"] = {"owner": "dev", "api_token": "glpat-" + "a" * 20}  # SYNTHETIC

    result = await writer.write("jira", "PROJ-1", {"summary": "s", **envelope})

    assert result.startswith("quarantined://")
    assert event_bus.published == []
