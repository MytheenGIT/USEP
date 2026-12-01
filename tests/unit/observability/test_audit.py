from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
from uuid import uuid4

import pytest
from tests.fakes.audit_store import InMemoryAuditStore
from tests.fakes.clock import FakeClock

from usep.ingestion.ports.audit import AuditEvent
from usep.observability.audit import (
    GENESIS_HASH,
    AuditChainBrokenError,
    AuditPhase,
    AuditWriteError,
    AuditWriter,
    MirroredStore,
    RecordStatus,
    ResultNotRecordedError,
    check_details,
    guarded,
    replay,
    verify_chain,
)

TENANT = uuid4()


def _writer(store, tenant=TENANT) -> AuditWriter:
    return AuditWriter(store, tenant_id=tenant, clock=FakeClock(), actor="svc", component="C-01")


async def _write_n(writer: AuditWriter, n: int, run_id=None) -> None:
    for i in range(n):
        await writer.write(
            action="object.imported", phase=AuditPhase.EVENT, status="ok", run_id=run_id, details={"count": i}
        )


@pytest.mark.asyncio
async def test_chain_links_each_record_to_the_one_before() -> None:
    store = InMemoryAuditStore()
    await _write_n(_writer(store), 3)

    records = await store.list_for_tenant(TENANT)
    verify_chain(records)
    assert [r.chain_seq for r in sorted(records, key=lambda r: r.chain_seq)] == [1, 2, 3]
    assert min(records, key=lambda r: r.chain_seq).prev_hash == GENESIS_HASH


@pytest.mark.asyncio
async def test_an_edited_record_breaks_the_chain() -> None:
    store = InMemoryAuditStore()
    await _write_n(_writer(store), 3)
    records = await store.list_for_tenant(TENANT)
    edited = dataclasses.replace(records[1], details={"count": 999})

    with pytest.raises(AuditChainBrokenError):
        verify_chain([records[0], edited, records[2]])


@pytest.mark.asyncio
async def test_a_removed_record_breaks_the_chain() -> None:
    store = InMemoryAuditStore()
    await _write_n(_writer(store), 3)
    records = await store.list_for_tenant(TENANT)

    with pytest.raises(AuditChainBrokenError):
        verify_chain([records[0], records[2]])


@pytest.mark.asyncio
async def test_concurrent_writes_for_one_tenant_still_form_one_chain() -> None:
    store = InMemoryAuditStore()
    writer = _writer(store)

    await asyncio.gather(*(_write_n(writer, 1) for _ in range(20)))

    verify_chain(await store.list_for_tenant(TENANT))


@pytest.mark.asyncio
async def test_a_guarded_action_writes_intent_then_result_around_it() -> None:
    store = InMemoryAuditStore()
    calls: list[str] = []

    async def commit() -> str:
        calls.append("ran")
        return "done"

    result = await guarded(_writer(store), action="action.commit", details={"object_id": "x"}, run=commit)

    assert result == "done"
    assert calls == ["ran"]
    phases = [(r.phase, r.status) for r in sorted(store.rows, key=lambda r: r.chain_seq)]
    assert phases == [(AuditPhase.INTENT, RecordStatus.PENDING), (AuditPhase.RESULT, RecordStatus.OK)]


@pytest.mark.asyncio
async def test_no_audit_no_action_when_the_intent_cannot_be_written() -> None:
    calls: list[str] = []

    async def commit() -> None:
        calls.append("ran")

    with pytest.raises(AuditWriteError):
        await guarded(_writer(InMemoryAuditStore(fail=True)), action="action.commit", details={}, run=commit)
    assert calls == []


@pytest.mark.asyncio
async def test_commit_blocked_when_the_second_audit_location_fails() -> None:
    primary, secondary = InMemoryAuditStore(), InMemoryAuditStore(fail=True)
    calls: list[str] = []

    async def commit() -> None:
        calls.append("ran")

    with pytest.raises(AuditWriteError):
        await guarded(
            _writer(MirroredStore(primary, secondary)), action="action.commit", details={}, run=commit
        )
    assert calls == []


@pytest.mark.asyncio
async def test_a_failed_action_is_recorded_as_failed_and_the_error_is_kept() -> None:
    store = InMemoryAuditStore()

    async def commit() -> None:
        raise RuntimeError("source refused")

    with pytest.raises(RuntimeError):
        await guarded(_writer(store), action="action.commit", details={}, run=commit)
    last = max(store.rows, key=lambda r: r.chain_seq)
    assert (last.phase, last.status) == (AuditPhase.RESULT, RecordStatus.FAILED)
    assert last.details["exception_type"] == "RuntimeError"


@pytest.mark.asyncio
async def test_replay_returns_one_runs_records_in_chain_order() -> None:
    store = InMemoryAuditStore()
    run_a, run_b = uuid4(), uuid4()
    writer = _writer(store)
    await _write_n(writer, 2, run_id=run_a)
    await _write_n(writer, 1, run_id=run_b)

    records = replay(await store.list_for_tenant(TENANT), run_a)

    assert [r.run_id for r in records] == [run_a, run_a]
    assert [r.chain_seq for r in records] == [1, 2]


@pytest.mark.asyncio
async def test_replay_refuses_a_broken_chain() -> None:
    store = InMemoryAuditStore()
    run = uuid4()
    await _write_n(_writer(store), 2, run_id=run)
    records = await store.list_for_tenant(TENANT)
    tampered = [dataclasses.replace(records[0], details={"count": 42}), records[1]]

    with pytest.raises(AuditChainBrokenError):
        replay(tampered, run)


@pytest.mark.asyncio
async def test_ingestion_audit_events_are_written_as_event_records() -> None:
    store = InMemoryAuditStore()
    event = AuditEvent(
        source="jira",
        action="object.imported",
        status="ok",
        at=FakeClock().now(),
        details={"object_id": "PROJ-1"},
    )

    await _writer(store).record(event)

    (row,) = store.rows
    assert (row.phase, row.action, row.details["object_id"], row.details["source"]) == (
        AuditPhase.EVENT,
        "object.imported",
        "PROJ-1",
        "jira",
    )


@pytest.mark.parametrize(
    "details",
    [
        {"note": "the quick brown fox jumps over the lazy dog again and again"},
        {"Bad Key": 1},
        {"nested": {"x": "free text"}},
    ],
)
def test_free_text_and_bad_keys_are_rejected(details: dict) -> None:
    with pytest.raises(ValueError, match="audit detail"):
        check_details(details)


def test_identifiers_counts_and_flags_are_accepted() -> None:
    check_details({"object_id": "PROJ-1", "content_hash": "ab12", "counts": {"Q-PII": 2}, "ok": True, "n": 3})


def test_object_names_with_spaces_and_non_ascii_are_accepted() -> None:
    check_details({"object_id": "Q3 Plan — draft.docx"})


def test_a_nested_count_key_must_be_plain() -> None:
    with pytest.raises(ValueError, match="count key"):
        check_details({"counts": {"my note": 1}})


def test_a_control_character_is_refused() -> None:
    with pytest.raises(ValueError, match="audit detail"):
        check_details({"object_id": "PROJ-1\nsecond line"})


@pytest.mark.asyncio
async def test_a_removed_newest_record_is_caught_by_the_checkpoint_head() -> None:
    store = InMemoryAuditStore()
    await _write_n(_writer(store), 3)
    records = sorted(await store.list_for_tenant(TENANT), key=lambda r: r.chain_seq)
    checkpoint_head = records[-1].record_hash

    verify_chain(records, expected_head=checkpoint_head)
    with pytest.raises(AuditChainBrokenError, match="checkpoint"):
        verify_chain(records[:-1], expected_head=checkpoint_head)


@pytest.mark.asyncio
async def test_a_committed_action_whose_result_cannot_be_recorded_keeps_its_result() -> None:
    primary, secondary = InMemoryAuditStore(), InMemoryAuditStore()
    writer = _writer(MirroredStore(primary, secondary))
    calls: list[str] = []

    async def commit() -> str:
        calls.append("ran")
        secondary.fail = True  # the result write will fail; the intent was already written
        return "committed"

    with pytest.raises(ResultNotRecordedError) as info:
        await guarded(writer, action="action.commit", details={}, run=commit)
    assert info.value.result == "committed"
    assert calls == ["ran"]


@pytest.mark.asyncio
async def test_a_cancelled_action_still_writes_a_failed_result() -> None:
    import asyncio

    store = InMemoryAuditStore()

    async def commit() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await guarded(_writer(store), action="action.commit", details={}, run=commit)
    last = max(store.rows, key=lambda r: r.chain_seq)
    assert (last.phase, last.status) == (AuditPhase.RESULT, RecordStatus.FAILED)


@pytest.mark.asyncio
async def test_a_microsecond_edit_to_the_time_is_detected() -> None:
    store = InMemoryAuditStore()
    await _write_n(_writer(store), 2)
    records = sorted(await store.list_for_tenant(TENANT), key=lambda r: r.chain_seq)
    edited = dataclasses.replace(records[0], at=records[0].at + dt.timedelta(microseconds=800))

    with pytest.raises(AuditChainBrokenError):
        verify_chain([edited, records[1]])


@pytest.mark.asyncio
async def test_the_same_instant_in_another_offset_still_verifies() -> None:
    store = InMemoryAuditStore()
    await _write_n(_writer(store), 2)
    records = sorted(await store.list_for_tenant(TENANT), key=lambda r: r.chain_seq)
    other_zone = dt.timezone(dt.timedelta(hours=5, minutes=30))
    moved = dataclasses.replace(records[0], at=records[0].at.astimezone(other_zone))

    verify_chain([moved, records[1]])


@pytest.mark.asyncio
async def test_after_a_secondary_failure_writes_stop_instead_of_forking() -> None:
    primary, secondary = InMemoryAuditStore(), InMemoryAuditStore()
    writer = _writer(MirroredStore(primary, secondary))
    await writer.write(action="a", phase=AuditPhase.EVENT, status="ok")

    secondary.fail = True
    with pytest.raises(AuditWriteError):
        await writer.write(action="b", phase=AuditPhase.EVENT, status="ok")
    secondary.fail = False
    with pytest.raises(AuditWriteError):
        await writer.write(action="c", phase=AuditPhase.EVENT, status="ok")

    verify_chain(await secondary.list_for_tenant(TENANT))  # the secondary has no gap
    assert len(await secondary.list_for_tenant(TENANT)) == 1


@pytest.mark.asyncio
async def test_an_import_whose_id_the_rules_refuse_is_still_recorded_with_a_digest() -> None:
    store = InMemoryAuditStore()
    event = AuditEvent(
        source="jira",
        action="object.imported",
        status="ok",
        at=FakeClock().now(),
        details={"object_id": " ".join(f"word{i}" for i in range(12))},  # more words than the rules allow
    )

    await _writer(store).record(event)

    (row,) = store.rows
    assert row.details["object_id"] == "withheld"  # no digest of the refused value is kept
    verify_chain(store.rows)


@pytest.mark.asyncio
async def test_a_digest_on_the_event_is_sealed_as_content_hash_even_if_the_detector_would_match_it() -> None:
    digest = "4111111111111111" + "a" * 48  # SYNTHETIC: a Luhn-valid test number inside a hex digest
    store = InMemoryAuditStore()
    event = AuditEvent(
        source="jira",
        action="object.imported",
        status="ok",
        at=FakeClock().now(),
        details={"object_id": "PROJ-1"},
        content_hash=digest,
    )

    await _writer(store).record(event)

    (row,) = store.rows
    assert row.details["content_hash"] == digest
    verify_chain(store.rows)


@pytest.mark.asyncio
async def test_a_digest_shaped_secret_under_details_is_withheld_not_stored() -> None:
    store = InMemoryAuditStore()
    event = AuditEvent(
        source="jira",
        action="object.imported",
        status="ok",
        at=FakeClock().now(),
        details={"content_hash": "4111111111111111" + "a" * 48},  # SYNTHETIC
    )

    await _writer(store).record(event)

    (row,) = store.rows
    assert row.details["content_hash"] == "withheld"


@pytest.mark.asyncio
async def test_a_withheld_detail_is_counted_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from usep.observability import audit as audit_module

    counted: list[str] = []
    monkeypatch.setattr(audit_module, "_count", lambda name, **labels: counted.append(name))
    store = InMemoryAuditStore()
    event = AuditEvent(
        source="jira",
        action="object.imported",
        status="ok",
        at=FakeClock().now(),
        details={"object_id": " ".join(f"word{i}" for i in range(12))},
    )

    await _writer(store).record(event)

    assert counted == ["usep_audit_withheld_total"]


@pytest.mark.asyncio
async def test_a_refused_import_record_is_counted_and_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from usep.observability import audit as audit_module

    counted: list[str] = []
    monkeypatch.setattr(audit_module, "_count", lambda name, **labels: counted.append(name))
    event = AuditEvent(
        source="jira", action="bad action", status="ok", at=FakeClock().now(), details={"object_id": "PROJ-1"}
    )

    with pytest.raises(ValueError):
        await _writer(InMemoryAuditStore()).record(event)

    assert counted == ["usep_audit_write_failures_total"]
