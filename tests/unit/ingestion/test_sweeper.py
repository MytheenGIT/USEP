from __future__ import annotations

import datetime as dt
from uuid import UUID

import pytest
from tests.fakes.audit import InMemoryAudit
from tests.fakes.clock import FakeClock
from tests.fakes.event_bus import InMemoryEventBus
from tests.fakes.key_store import InMemoryKeyEncryption
from tests.fakes.object_store import InMemoryObjectStore
from tests.fakes.quarantine import InMemoryQuarantine
from tests.fakes.raw_index import InMemoryRawIndex

from usep.ingestion.raw.sweeper import sweep_unpublished
from usep.ingestion.raw.writer import RawPayloadWriter

TENANT = UUID("11111111-1111-7111-8111-111111111111")
RUN = UUID("22222222-2222-7222-8222-222222222222")
FAR_FUTURE = dt.datetime(2100, 1, 1, tzinfo=dt.UTC)


def _envelope() -> dict:
    return {"_usep": {"object_type": "issue", "scope_id": "PROJ", "checkpoint": "c1"}}


def _world():
    raw_index, object_store = InMemoryRawIndex(), InMemoryObjectStore()
    writer = RawPayloadWriter(
        raw_index, object_store, InMemoryKeyEncryption(), InMemoryEventBus(),
        InMemoryQuarantine(), InMemoryAudit(), FakeClock(), TENANT, RUN,
    )  # fmt: skip
    return writer, raw_index, object_store


@pytest.mark.asyncio
async def test_a_row_whose_blob_never_landed_is_swept_and_revived_by_the_next_fetch() -> None:
    writer, raw_index, object_store = _world()
    real_put = object_store.put

    async def failing_put(key: str, data: bytes) -> None:
        raise OSError("store down")

    object_store.put = failing_put  # type: ignore[method-assign]
    assert (await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})).startswith("failed://")
    object_store.put = real_put  # type: ignore[method-assign]

    swept = await sweep_unpublished(
        raw_index, object_store, tenant_id=TENANT, cutoff=FAR_FUTURE, now=dt.datetime.now(dt.UTC)
    )
    assert swept == 1

    key = await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})
    assert not key.startswith("failed://")
    assert await object_store.exists(key)


@pytest.mark.asyncio
async def test_a_row_with_its_blob_in_place_is_not_swept() -> None:
    writer, raw_index, object_store = _world()

    async def failing_publish(event) -> None:
        raise OSError("bus down")  # the blob is written, the publish fails: the row stays unpublished

    writer._event_bus.publish_raw = failing_publish  # type: ignore[attr-defined]
    assert (await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})).startswith("failed://")

    swept = await sweep_unpublished(
        raw_index, object_store, tenant_id=TENANT, cutoff=FAR_FUTURE, now=dt.datetime.now(dt.UTC)
    )
    assert swept == 0


@pytest.mark.asyncio
async def test_unpublished_versions_stay_listed_so_a_deletion_shreds_them_too() -> None:
    writer, raw_index, object_store = _world()

    async def failing_put(key: str, data: bytes) -> None:
        raise OSError("store down")

    object_store.put = failing_put  # type: ignore[method-assign]
    await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})

    assert len(await raw_index.list_extant_by_scope(TENANT, "jira", "PROJ")) == 1


@pytest.mark.asyncio
async def test_a_source_deletion_shreds_an_unpublished_version_as_well() -> None:
    from usep.ingestion.cursor.reconcile import reconcile_scope

    writer, raw_index, _object_store = _world()
    await writer.write("jira", "PROJ-1", {"summary": "v1", **_envelope()})

    async def failing_publish(event) -> None:
        raise OSError("bus down")

    writer._event_bus.publish_raw = failing_publish  # type: ignore[attr-defined]
    await writer.write(
        "jira", "PROJ-1", {"summary": "v2", **_envelope()}
    )  # v2: blob written, never published

    t0 = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    for at in (t0, t0 + dt.timedelta(hours=21)):  # the two-sighting rule needs a confirming second run
        await reconcile_scope(
            raw_index, tenant_id=TENANT, source="jira", scope_id="PROJ", listed_object_types=frozenset({"issue"}),
            # The source still lists PROJ-2, so the "no objects of this type" guard does not apply to PROJ-1.
            source_ids=frozenset({("issue", "PROJ-2")}), source_versions={("issue", "PROJ-2"): "x"},
            listing_complete=True, now=at,
        )  # fmt: skip

    assert len(raw_index.all_refs()) == 2
    assert all(ref.tombstoned_at is not None for ref in raw_index.all_refs())


@pytest.mark.asyncio
async def test_a_repair_touch_beats_a_concurrent_sweep() -> None:
    writer, raw_index, object_store = _world()

    async def failing_put(key: str, data: bytes) -> None:
        raise OSError("store down")

    object_store.put = failing_put  # type: ignore[method-assign]
    await writer.write("jira", "PROJ-1", {"summary": "s", **_envelope()})
    ref = raw_index.all_refs()[0]
    now = dt.datetime.now(dt.UTC)

    assert await raw_index.touch_unpublished(ref, at=now)  # the writer starts its repair
    cutoff = now - dt.timedelta(hours=1)
    assert not await raw_index.tombstone_unpublished_before(ref, cutoff=cutoff, at=now)  # the sweep loses
    assert raw_index.all_refs()[0].tombstoned_at is None


class _Clock:
    def __init__(self, at: dt.datetime) -> None:
        self.at = at

    def now(self) -> dt.datetime:
        return self.at


@pytest.mark.asyncio
async def test_a_slow_repair_is_not_swept_while_its_blob_is_being_written() -> None:
    clock = _Clock(dt.datetime(2026, 12, 1, tzinfo=dt.UTC))
    raw_index, object_store, key_store = InMemoryRawIndex(), InMemoryObjectStore(), InMemoryKeyEncryption()
    event_bus = InMemoryEventBus()
    writer = RawPayloadWriter(
        raw_index,
        object_store,
        key_store,
        event_bus,
        InMemoryQuarantine(),
        InMemoryAudit(),
        clock,
        TENANT,
        RUN,
    )
    payload = {"summary": "s", **_envelope()}
    real_put = object_store.put

    async def failing_put(key: str, data: bytes) -> None:
        raise OSError("store down")

    object_store.put = failing_put  # type: ignore[method-assign]
    await writer.write("jira", "PROJ-1", payload)  # the row is left unpublished with no blob

    # The retry starts at T0, and 10 hours pass before its repair is written.
    real_find = raw_index.find

    async def slow_find(*args, **kwargs):
        clock.at += dt.timedelta(hours=10)
        return await real_find(*args, **kwargs)

    raw_index.find = slow_find  # type: ignore[method-assign]
    sweep_result: list[int] = []

    async def put_during_a_sweep(key: str, data: bytes) -> None:
        sweep_result.append(
            await sweep_unpublished(
                raw_index,
                object_store,
                tenant_id=TENANT,
                cutoff=clock.at - dt.timedelta(hours=1),
                now=clock.at,
            )
        )
        await real_put(key, data)

    object_store.put = put_during_a_sweep  # type: ignore[method-assign]
    result = await writer.write("jira", "PROJ-1", payload)

    assert sweep_result == [0]  # the sweep saw the row as fresh and left it alone
    assert not result.startswith("failed://")
    assert raw_index.all_refs()[0].tombstoned_at is None


@pytest.mark.asyncio
async def test_an_unpublished_newer_version_does_not_hide_a_source_change_from_reconciliation() -> None:
    from usep.ingestion.cursor.reconcile import reconcile_scope

    writer, raw_index, object_store = _world()

    def versioned(source_version: str) -> dict:
        return {"summary": source_version, "_usep": {"object_type": "issue", "scope_id": "PROJ",
                "checkpoint": "c1", "source_version": source_version}}  # fmt: skip

    await writer.write("jira", "PROJ-1", versioned("1"))  # v1 is published

    real_put = object_store.put

    async def failing_put(key: str, data: bytes) -> None:
        raise OSError("store down")

    object_store.put = failing_put  # type: ignore[method-assign]
    await writer.write("jira", "PROJ-1", versioned("2"))  # v2 is stored unpublished, with no blob
    object_store.put = real_put  # type: ignore[method-assign]

    diff = await reconcile_scope(
        raw_index, tenant_id=TENANT, source="jira", scope_id="PROJ", listed_object_types=frozenset({"issue"}),
        source_ids=frozenset({("issue", "PROJ-1")}), source_versions={("issue", "PROJ-1"): "2"},
        listing_complete=True, now=dt.datetime.now(dt.UTC),
    )  # fmt: skip

    assert (
        "issue",
        "PROJ-1",
    ) in diff.stale  # the published v1 is stale against the source's v2, so it is refetched
