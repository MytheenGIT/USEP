"""Reconciliation deletes stored objects the source no longer reports, on the first run that misses them."""

from __future__ import annotations

from uuid import uuid4

import pytest
from tests.fakes.object_store import InMemoryObjectStore

from usep.ingestion.cursor.reconcile import reconcile_scope


@pytest.mark.asyncio
async def test_extra_objects_are_deleted_and_missing_ones_reported() -> None:
    tenant = uuid4()
    store = InMemoryObjectStore()
    base = f"raw/{tenant}/jira/PROJ/issue"
    store.objects[f"{base}/KEEP-1/aaa.json"] = b"x"
    store.objects[f"{base}/GONE/with/slash/bbb.json"] = b"x"  # object ids may contain "/"
    store.objects[f"raw/{tenant}/jira/OTHER/issue/KEEP-1/ccc.json"] = b"x"  # another scope is untouched

    result = await reconcile_scope(
        store,
        tenant_id=tenant,
        source="jira",
        scope_id="PROJ",
        source_ids=frozenset({"KEEP-1", "NEW-2"}),
        source_versions={"KEEP-1": "aaa", "NEW-2": "ddd"},
    )

    assert result.extra == frozenset({"GONE/with/slash"})
    assert result.missing == frozenset({"NEW-2"})
    assert set(store.objects) == {f"{base}/KEEP-1/aaa.json", f"raw/{tenant}/jira/OTHER/issue/KEEP-1/ccc.json"}


@pytest.mark.asyncio
async def test_an_empty_source_listing_deletes_nothing() -> None:
    tenant = uuid4()
    store = InMemoryObjectStore()
    store.objects[f"raw/{tenant}/jira/PROJ/issue/KEEP-1/aaa.json"] = b"x"

    with pytest.raises(ValueError):
        await reconcile_scope(store, tenant_id=tenant, source="jira", scope_id="PROJ", source_ids=frozenset(), source_versions={})
    assert len(store.objects) == 1
