"""The normalize step: after a sync stores its raw objects, each one is decrypted, has its secrets and restricted personal
data masked, gets a sensitivity label, and is written back to the object store under ``normalized/<normalize_id>/`` with
the same sealing as raw objects. One ``normalize`` row per run holds one hash over the sorted file hashes.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from typing import Any
from uuid import UUID

import structlog
from db.connector_registry import ConnectorRegistry

from usep.ingestion.domain.raw_object import canonicalize, content_hash
from usep.ingestion.normalize.classify import classify
from usep.ingestion.normalize.redact import mask_payload
from usep.ingestion.ports.key_store import KeyEncryptionPort
from usep.ingestion.ports.object_store import ObjectStorePort
from usep.ingestion.raw.sealed import open_sealed, seal

logger = structlog.get_logger(__name__)

CONCURRENCY = 8


async def read_raw_object(store: ObjectStorePort, keys: KeyEncryptionPort, tenant_id: UUID, object_key: str) -> dict:
    """The decrypted JSON of one raw object. Raises FileNotFoundError when the object is gone (deleted or never written)."""
    try:
        blob = await store.get(object_key)
    except FileNotFoundError as exc:
        raise LookupError("no readable raw object with that key (unknown, or erased)") from exc
    return json.loads(await open_sealed(blob, object_key, tenant_id, keys))


class NormalizeJob:
    def __init__(
        self,
        registry: ConnectorRegistry,
        object_store: ObjectStorePort,
        key_store: KeyEncryptionPort,
        tenant_id: UUID,
    ) -> None:
        self._registry = registry
        self._store = object_store
        self._keys = key_store
        self._tenant_id = tenant_id

    async def run(self, activity_row_id: UUID, source: str, landed: list[tuple[str, dict[str, Any]]]) -> None:
        if not landed:
            return
        normalize_id = await self._registry.start_normalize(activity_row_id)
        sem = asyncio.Semaphore(CONCURRENCY)
        results = await asyncio.gather(
            *(self._normalize_one(sem, normalize_id, source, key, acl) for key, acl in landed)
        )
        digests = [digest for digest, _, _ in results if digest]
        errors = [error for _, _, error in results if error]
        await self._registry.finish_normalize(
            normalize_id,
            status="FAILED" if errors and not digests else "PASSED",
            details="; ".join(errors[:3]) or None,
            size=sum(size for _, size, _ in results),
            hash_key=content_hash(canonicalize(sorted(digests))),
        )

    async def _normalize_one(
        self,
        sem: asyncio.Semaphore,
        normalize_id: UUID | None,
        source: str,
        object_key: str,
        acl: dict[str, Any],
    ) -> tuple[str | None, int, str | None]:
        async with sem:
            try:
                raw = await read_raw_object(self._store, self._keys, self._tenant_id, object_key)
                counts: Counter[str] = Counter()
                masked = mask_payload(raw, counts)
                document = {
                    "source": source,
                    "object_key": object_key,
                    "label": classify(masked, acl, counts),
                    "masked": dict(counts),
                    "payload": masked,
                }
                canonical = canonicalize(document)
                out_key = f"normalized/{normalize_id}/{object_key.removeprefix('raw/')}"  # full path: the same content under two scopes is two objects
                await self._store.put(out_key, await seal(canonical, out_key, self._tenant_id, self._keys))
                return content_hash(canonical), len(canonical), None
            except Exception as exc:  # noqa: BLE001 -- one object's failure leaves the others normalized
                logger.warning("normalize.object_failed", object_key=object_key, error=type(exc).__name__)
                return None, 0, f"{object_key}: {type(exc).__name__}"
