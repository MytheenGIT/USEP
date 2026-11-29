"""`ReconciliationDiff` and the tombstone decision (LLD §4.2; D14)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

type ObjectKey = tuple[str, str]
"""`(object_type, object_id)`. An ID alone is not unique: issue 5 and merge request 5 can share a scope."""


@dataclass(frozen=True, slots=True)
class ReconciliationDiff[K]:
    """Keys that are missing from the store, extra in the store, or stale there."""

    missing: frozenset[K]  # in the source, not stored
    extra: frozenset[K]  # stored, not in the source
    stale: frozenset[K]  # stored version differs from the source's


def diff[K](
    source_ids: frozenset[K],
    source_versions: Mapping[K, str],
    stored_ids: frozenset[K],
    stored_versions: Mapping[K, str | None],
) -> ReconciliationDiff[K]:
    """Missing, extra and stale sets (LLD §4.2).

    Staleness is a version *mismatch*, not an ordering comparison — the cursor/version encoding is
    opaque to this layer (section 5.4), so any difference from the source's reported version is
    treated as stale and refetched; this is conservative (it can refetch an object whose stored
    version happens to be newer, which a correct connector should not produce) rather than risk
    missing a real update by trying to order values whose type this layer does not know.
    `stored_versions` holds the source's own version string recorded when the object was stored;
    `None` means unknown, which counts as stale.
    """
    missing = source_ids - stored_ids
    extra = stored_ids - source_ids
    stale = frozenset(
        object_id
        for object_id in (source_ids & stored_ids)
        if stored_versions.get(object_id) is None
        or stored_versions.get(object_id) != source_versions.get(object_id)
    )
    return ReconciliationDiff(missing=missing, extra=extra, stale=stale)


def should_tombstone(
    *,
    first_seen_extra_at: datetime | None,
    now: datetime,
    min_age_seconds: int,
    still_absent: bool,
) -> bool:
    """Return whether an absent object may be tombstoned now (D14).

    Tombstone only when `first_seen_extra_at` is at least `min_age_seconds` old (default 72000s =
    20h) and the object is still absent on this run, so a transient API gap can never delete data on
    its own.
    """
    if first_seen_extra_at is None or not still_absent:
        return False
    return (now - first_seen_extra_at) >= timedelta(seconds=min_age_seconds)
