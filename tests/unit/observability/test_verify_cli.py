from __future__ import annotations

import json
from uuid import uuid4

import pytest
from tests.fakes.audit_store import InMemoryAuditStore
from tests.fakes.clock import FakeClock

from usep.observability.audit import AuditPhase, AuditWriter, RecordStatus
from usep.observability.verify_cli import (
    ConfigurationError,
    checkpoint_key,
    load_checkpoint,
    make_checkpoint,
    save_checkpoint,
    verify_against,
)

TENANT = uuid4()
KEY = b"k" * 40  # SYNTHETIC key for tests


async def _chain(store: InMemoryAuditStore, n: int) -> None:
    writer = AuditWriter(store, tenant_id=TENANT, clock=FakeClock(), actor="svc", component="C-01")
    for i in range(n):
        await writer.write(action="a", phase=AuditPhase.EVENT, status=RecordStatus.OK, details={"count": i})


@pytest.mark.asyncio
async def test_a_checkpoint_file_verifies_and_never_contains_the_key(tmp_path) -> None:
    store = InMemoryAuditStore()
    await _chain(store, 2)
    out = tmp_path / "cp.json"
    save_checkpoint(await make_checkpoint(store, TENANT, KEY), out)

    assert KEY.decode() not in out.read_text()
    result = await verify_against(store, TENANT, KEY, load_checkpoint(out))
    assert result.ok and result.records == 2


@pytest.mark.asyncio
async def test_removing_the_newest_record_fails_the_check(tmp_path) -> None:
    store = InMemoryAuditStore()
    await _chain(store, 3)
    out = tmp_path / "cp.json"
    save_checkpoint(await make_checkpoint(store, TENANT, KEY), out)
    store.rows = store.rows[:-1]

    result = await verify_against(store, TENANT, KEY, load_checkpoint(out))

    assert not result.ok


@pytest.mark.asyncio
async def test_a_checkpoint_made_with_another_key_is_refused(tmp_path) -> None:
    store = InMemoryAuditStore()
    await _chain(store, 1)
    out = tmp_path / "cp.json"
    save_checkpoint(await make_checkpoint(store, TENANT, b"x" * 40), out)

    assert not (await verify_against(store, TENANT, KEY, load_checkpoint(out))).ok


def test_a_short_key_is_refused_with_the_variable_name_only() -> None:
    with pytest.raises(ConfigurationError, match="USEP_CHECKPOINT_KEY must be at least 32 bytes"):
        checkpoint_key({"USEP_CHECKPOINT_KEY": "short"})


def test_a_long_enough_key_is_accepted() -> None:
    assert checkpoint_key({"USEP_CHECKPOINT_KEY": "x" * 32}) == b"x" * 32


def test_the_checkpoint_file_is_plain_json(tmp_path) -> None:
    import asyncio

    store = InMemoryAuditStore()
    out = tmp_path / "cp.json"
    save_checkpoint(asyncio.run(make_checkpoint(store, TENANT, KEY)), out)

    assert set(json.loads(out.read_text())) == {"tenant_id", "chain_seq", "head_hash", "signature"}
