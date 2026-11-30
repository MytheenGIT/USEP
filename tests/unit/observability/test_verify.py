from __future__ import annotations

import dataclasses
import json
from uuid import uuid4

import pytest
from tests.fakes.audit_store import InMemoryAuditStore
from tests.fakes.clock import FakeClock
from tests.fakes.object_store import InMemoryObjectStore

from usep.observability.audit import AuditPhase, AuditWriter, RecordStatus
from usep.observability.verify import (
    checkpoint_is_authentic,
    sign_checkpoint,
    verify_from_store,
    write_worm_batch,
)

KEY = b"tenant-checkpoint-key-for-tests"  # SYNTHETIC
TENANT = uuid4()


async def _chain(n: int) -> InMemoryAuditStore:
    store = InMemoryAuditStore()
    writer = AuditWriter(store, tenant_id=TENANT, clock=FakeClock(), actor="svc", component="C-01")
    for i in range(n):
        await writer.write(
            action="object.imported", phase=AuditPhase.EVENT, status=RecordStatus.OK, details={"count": i}
        )
    return store


@pytest.mark.asyncio
async def test_an_untouched_chain_verifies_against_its_signed_checkpoint() -> None:
    store = await _chain(3)
    checkpoint = sign_checkpoint(TENANT, await store.list_for_tenant(TENANT), KEY)

    result = await verify_from_store(store, TENANT, checkpoint, KEY)

    assert result.ok and result.records == 3


@pytest.mark.asyncio
async def test_removing_the_newest_records_is_caught_by_the_checkpoint() -> None:
    store = await _chain(3)
    records = await store.list_for_tenant(TENANT)
    checkpoint = sign_checkpoint(TENANT, records, KEY)
    store.rows = [r for r in store.rows if r.chain_seq < 3]  # the newest record is deleted

    result = await verify_from_store(store, TENANT, checkpoint, KEY)

    assert not result.ok and "checkpoint" in result.reason


@pytest.mark.asyncio
async def test_a_forged_checkpoint_is_refused() -> None:
    store = await _chain(2)
    checkpoint = sign_checkpoint(TENANT, await store.list_for_tenant(TENANT), KEY)
    forged = {**checkpoint, "head_hash": "0" * 64}

    assert not checkpoint_is_authentic(forged, KEY)
    assert not (await verify_from_store(store, TENANT, forged, KEY)).ok


@pytest.mark.asyncio
async def test_an_edited_record_fails_verification() -> None:
    store = await _chain(2)
    records = await store.list_for_tenant(TENANT)
    checkpoint = sign_checkpoint(TENANT, records, KEY)
    store.rows = [dataclasses.replace(records[0], details={"count": 99}), records[1]]

    assert not (await verify_from_store(store, TENANT, checkpoint, KEY)).ok


@pytest.mark.asyncio
async def test_a_worm_batch_keeps_hashes_so_each_copy_verifies_alone() -> None:
    store = await _chain(3)
    records = await store.list_for_tenant(TENANT)
    objects = InMemoryObjectStore()

    key = await write_worm_batch(objects, TENANT, records)

    assert key is not None and key.startswith(f"audit/{TENANT}/")
    copied = json.loads(await objects.get(key))
    assert [c["chain_seq"] for c in copied] == [1, 2, 3]
    assert {c["record_hash"] for c in copied} == {r.record_hash for r in records}


@pytest.mark.asyncio
async def test_an_empty_batch_writes_nothing() -> None:
    assert await write_worm_batch(InMemoryObjectStore(), TENANT, []) is None
