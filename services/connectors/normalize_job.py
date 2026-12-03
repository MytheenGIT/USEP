"""The normalize step: after a sync stores its raw objects, each one is decrypted, has its secrets and restricted personal
data masked, gets a sensitivity label, and is written back to S3 under ``normalized/<normalize_id>/`` with the same
encryption as raw objects. One ``normalize`` row per run holds one hash over the sorted file hashes.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections import Counter
from typing import Any
from uuid import UUID

import structlog

from db.connector_registry import ConnectorRegistry
from db.ports_sql import SqlRawIndex
from usep.ingestion.domain.raw_object import RawObjectRef, canonicalize, content_hash
from usep.ingestion.normalize.classify import classify
from usep.ingestion.normalize.redact import mask_payload
from usep.ingestion.ports.key_store import KeyEncryptionPort
from usep.ingestion.ports.object_store import ObjectStorePort
from usep.ingestion.raw.crypto import decrypt, encrypt, generate_data_key, pack, unpack

logger = structlog.get_logger(__name__)

BATCH = 500  # keeps each IN (...) list under the Postgres bind-parameter limit
CONCURRENCY = 8


async def open_raw(ref: RawObjectRef | None, store: ObjectStorePort, keys: KeyEncryptionPort, tenant_id: UUID) -> dict:
    if ref is None or ref.wrapped_dek is None:
        raise LookupError("no readable raw object with that key (unknown, or erased)")
    data_key = await keys.unwrap(tenant_id, ref.wrapped_dek, ref.kek_id)
    aad = ref.object_key.encode("utf-8") + str(tenant_id).encode("utf-8")
    return json.loads(decrypt(unpack(await store.get(ref.object_key)), data_key, aad=aad))


async def read_raw_object(index: SqlRawIndex, store: ObjectStorePort, keys: KeyEncryptionPort, tenant_id: UUID, object_key: str) -> dict:
    refs = await index.list_by_key(tenant_id, object_key)
    return await open_raw(refs[0] if refs else None, store, keys, tenant_id)


class NormalizeJob:
    def __init__(
        self,
        registry: ConnectorRegistry,
        raw_index: SqlRawIndex,
        object_store: ObjectStorePort,
        key_store: KeyEncryptionPort,
        tenant_id: UUID,
    ) -> None:
        self._registry = registry
        self._raw_index = raw_index
        self._store = object_store
        self._keys = key_store
        self._tenant_id = tenant_id

    async def run(self, activity_row_id: UUID, source: str, landed: list[tuple[str, dict[str, Any]]]) -> None:
        if not landed:
            return
        normalize_id = await self._registry.start_normalize(activity_row_id)
        refs = await self._refs([key for key, _ in landed])
        sem = asyncio.Semaphore(CONCURRENCY)
        results = await asyncio.gather(
            *(self._normalize_one(sem, normalize_id, source, refs.get(key), key, acl) for key, acl in landed)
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

    async def _refs(self, keys: list[str]) -> dict[str, RawObjectRef]:
        found: dict[str, RawObjectRef] = {}
        for start in range(0, len(keys), BATCH):
            for ref in await self._raw_index.list_by_keys(self._tenant_id, keys[start : start + BATCH]):
                found[ref.object_key] = ref
        return found

    async def _normalize_one(
        self,
        sem: asyncio.Semaphore,
        normalize_id: UUID | None,
        source: str,
        ref: RawObjectRef | None,
        object_key: str,
        acl: dict[str, Any],
    ) -> tuple[str | None, int, str | None]:
        async with sem:
            try:
                raw = await open_raw(ref, self._store, self._keys, self._tenant_id)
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
                out_key = f"normalized/{normalize_id}/{object_key.rsplit('/', 1)[-1]}"
                await self._store.put(out_key, await self._seal(canonical, out_key))
                return content_hash(canonical), len(canonical), None
            except Exception as exc:  # noqa: BLE001 -- one object's failure leaves the others normalized
                logger.warning("normalize.object_failed", object_key=object_key, error=type(exc).__name__)
                return None, 0, f"{object_key}: {type(exc).__name__}"

    async def _seal(self, plaintext: bytes, out_key: str) -> bytes:
        data_key = generate_data_key()
        wrapped, kek_id = await self._keys.wrap(self._tenant_id, data_key)
        aad = out_key.encode("utf-8") + str(self._tenant_id).encode("utf-8")
        header = json.dumps({"kek_id": kek_id, "wrapped_dek": base64.b64encode(wrapped).decode()}).encode("utf-8")
        return header + b"\n" + pack(encrypt(plaintext, data_key, aad=aad))
