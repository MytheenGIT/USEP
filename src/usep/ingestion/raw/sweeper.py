"""Sweeper for index rows whose ciphertext never landed.

The writer inserts an index row before it writes the blob, so a failed put can leave an unpublished row with no
ciphertext. Its retry repairs the row only if the same content is seen again. This sweep handles the rest.

Not yet scheduled: nothing in this branch calls `sweep_unpublished`. Until a run loop calls it, such rows stay.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from usep.ingestion.ports.object_store import ObjectStorePort
from usep.ingestion.ports.raw_index import RawIndexPort


async def sweep_unpublished(
    raw_index: RawIndexPort,
    object_store: ObjectStorePort,
    *,
    tenant_id: UUID,
    cutoff: datetime,
    now: datetime,
) -> int:
    """Tombstone unpublished rows imported before `cutoff` whose ciphertext is missing. Returns how many.

    A tombstoned row is revived, with its blob written again, the next time its object is fetched. A row whose blob
    exists is left alone: it is either still in flight or already repaired by the writer.

    The blob check is not atomic with the tombstone, so the tombstone is conditional: it succeeds only while the row is
    still unpublished, live and older than `cutoff`. A writer retrying the row first touches it (a fresh `imported_at`),
    which makes the conditional tombstone fail, so the writer never publishes a tombstoned key.
    """
    swept = 0
    for ref in await raw_index.list_unpublished_before(tenant_id, cutoff):
        if not await object_store.exists(ref.object_key) and await raw_index.tombstone_unpublished_before(
            ref, cutoff=cutoff, at=now
        ):
            swept += 1
    return swept
