"""Reconciliation: generic, source-agnostic.

Missing and stale objects are surfaced for immediate re-fetch; an object the source no longer
reports is tombstoned only after a second, later confirmation at least 20 hours after it was first
seen extra.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from usep.core.defaults import DEFAULT_TOMBSTONE_MIN_AGE_S
from usep.ingestion.domain.raw_object import RawObjectRef
from usep.ingestion.domain.reconciliation import ObjectKey, ReconciliationDiff, diff, should_tombstone
from usep.ingestion.ports.raw_index import RawIndexPort

logger = logging.getLogger(__name__)


async def reconcile_scope(
    raw_index: RawIndexPort,
    *,
    tenant_id: UUID,
    source: str,
    scope_id: str,
    listed_object_types: frozenset[str],
    source_ids: frozenset[ObjectKey],
    source_versions: Mapping[ObjectKey, str],
    listing_complete: bool,
    now: datetime,
    tombstone_min_age_seconds: int = DEFAULT_TOMBSTONE_MIN_AGE_S,
) -> ReconciliationDiff[ObjectKey]:
    """Compares the source's current object/version listing against what's stored for this scope.

    Missing and stale object_ids are returned for the caller to fetch immediately on the live lane
    (fetching itself is source-specific and out of scope here). Extra objects get
    `first_seen_extra_at` set on first sight, and every stored version of one is tombstoned
    (crypto-shred) only once that timestamp is at least `tombstone_min_age_seconds` old and the
    object is still absent on this run. An object that is back in the source has its earlier absence
    forgotten.

    A stored version the connector never reported counts as stale and is refetched: that costs API calls, but the
    alternative is missing an update. Connectors should send `source_version` on every object.

    An incomplete listing, or one with no objects at all for a scope that has stored objects, is
    treated as lost access or a source fault, not as a mass deletion: nothing is marked or
    tombstoned and a warning is logged. Removing a whole scope belongs to the scope-removal
    workflow.

    Args:
        raw_index: The raw-object index for this tenant.
        tenant_id: Tenant whose objects are compared.
        source: Source system name.
        scope_id: Scope within the source.
        listed_object_types: The object types this listing covers. Stored objects of any other type
            are left alone: a listing that skipped a type must not make that type look deleted.
        source_ids: Every `(object_type, object_id)` the source currently lists in this scope.
        source_versions: The source's version for each `(object_type, object_id)`.
        listing_complete: Whether the listing covers the whole scope. Pass `False` when paging
            stopped early or a page failed: a partial list would make every other object look gone.
        now: Current time, supplied by the caller's `Clock`.
        tombstone_min_age_seconds: Minimum time between first and confirming absence.

    Returns:
        The missing, extra and stale `(object_type, object_id)` sets.
    """
    stored = await raw_index.list_extant_by_scope(tenant_id, source, scope_id)
    versions_by_object = _group_by_object([r for r in stored if r.object_type in listed_object_types])

    # The newest stored version is the one compared with the source; older ones are history.
    current = {
        key: max(refs, key=lambda r: (r.imported_at, r.event_id)) for key, refs in versions_by_object.items()
    }
    # Only published versions are compared with the source. An unpublished newer version has no announced content,
    # so it must not hide the published one: the source's change is then reported as stale and refetched.
    published = {
        key: max((r for r in refs if r.published_at is not None), key=lambda r: (r.imported_at, r.event_id))
        for key, refs in versions_by_object.items()
        if any(r.published_at is not None for r in refs)
    }
    stored_versions = {key: ref.source_version for key, ref in published.items()}
    result = diff(source_ids, source_versions, frozenset(published), stored_versions)
    # Every live object the source no longer lists is extra, published or not, so a deletion shreds all its versions.
    result = ReconciliationDiff(
        missing=result.missing,
        extra=frozenset(key for key in current if key not in source_ids),
        stale=result.stale,
    )

    if not listing_complete:
        logger.warning(
            "reconcile skipped: the source listing is incomplete",
            extra={"source": source, "scope_id": scope_id, "listed_objects": len(source_ids)},
        )
        return _without_extra(result)

    # A type the complete listing does not return is deleted like any other object: two sightings at least
    # `tombstone_min_age_seconds` apart. A single bad listing cannot shred it; a listing that stays empty for that long can.
    for key in source_ids & current.keys():
        if current[key].first_seen_extra_at is not None:
            await raw_index.clear_first_seen_extra(current[key])

    for key in result.extra:
        await _mark_or_tombstone(
            raw_index, current[key], versions_by_object[key], now, tombstone_min_age_seconds
        )

    return result


def _group_by_object(refs: list[RawObjectRef]) -> dict[ObjectKey, list[RawObjectRef]]:
    """Group index rows by type and ID, so every stored version of one object is found together."""
    grouped: dict[ObjectKey, list[RawObjectRef]] = {}
    for ref in refs:
        grouped.setdefault((ref.object_type, ref.object_id), []).append(ref)
    return grouped


async def _mark_or_tombstone(
    raw_index: RawIndexPort,
    current: RawObjectRef,
    versions: list[RawObjectRef],
    now: datetime,
    min_age_seconds: int,
) -> None:
    """Mark an absent object on first sight; tombstone every version once the absence is confirmed."""
    if current.first_seen_extra_at is None:
        await raw_index.mark_first_seen_extra(current, at=now)
    elif should_tombstone(
        first_seen_extra_at=current.first_seen_extra_at,
        now=now,
        min_age_seconds=min_age_seconds,
        still_absent=True,
    ):
        for version in versions:
            await raw_index.tombstone(version, at=now)


def _without_extra(result: ReconciliationDiff[ObjectKey]) -> ReconciliationDiff[ObjectKey]:
    """A skipped run confirmed no absences, so its diff must not tell callers anything was removed."""
    return ReconciliationDiff(missing=result.missing, extra=frozenset(), stale=result.stale)
