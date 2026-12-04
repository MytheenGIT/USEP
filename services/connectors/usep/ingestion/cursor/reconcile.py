"""Reconciliation: generic, source-agnostic. Missing and stale objects are surfaced for immediate re-fetch; an object
the source no longer reports is deleted (crypto-shred: its wrapped key goes with it) on the first run that misses it.
"""

from __future__ import annotations

from uuid import UUID

from usep.ingestion.domain.reconciliation import ReconciliationDiff, diff
from usep.ingestion.ports.object_store import ObjectStorePort


def _parse_key(key: str, prefix: str) -> tuple[str, str]:
    """(object_id, content_hash) from ``raw/{tenant}/{source}/{scope}/{object_type}/{object_id}/{hash}.json``.
    The object id may itself contain ``/``, so the hash is taken from the end and the type from the start."""
    _object_type, _, tail = key[len(prefix) :].partition("/")
    object_id, _, file_name = tail.rpartition("/")
    return object_id, file_name.removesuffix(".json")


async def reconcile_scope(
    object_store: ObjectStorePort,
    *,
    tenant_id: UUID,
    source: str,
    scope_id: str,
    source_ids: frozenset[str],
    source_versions: dict[str, str],
) -> ReconciliationDiff:
    """Compares the source's listing with the stored objects of this scope. Returns missing and stale object ids for
    the caller to fetch on the live lane. Stored objects the source no longer reports are deleted."""
    prefix = f"raw/{tenant_id}/{source}/{scope_id}/"
    keys_by_id: dict[str, list[str]] = {}
    versions: dict[str, str] = {}
    for key in await object_store.list_keys(prefix):
        object_id, content_hash = _parse_key(key, prefix)
        keys_by_id.setdefault(object_id, []).append(key)
        versions[object_id] = content_hash  # one stored version per object id is enough for the staleness check
    if keys_by_id and not source_ids:
        # An empty listing is more likely a failed or denied source read than a real wipe: deleting on it would erase the scope.
        raise ValueError(f"the source listed nothing for {source}/{scope_id}; refusing to delete {len(keys_by_id)} stored objects")

    result = diff(source_ids, source_versions, frozenset(keys_by_id), versions)
    for object_id in result.extra:
        for key in keys_by_id[object_id]:
            await object_store.delete(key)
    return result
