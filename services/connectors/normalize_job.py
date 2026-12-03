"""The normalize step: after a sync stores its raw objects, each one is decrypted, has its secrets and restricted
personal data masked, gets a sensitivity label, and is written as a JSON envelope to
``normalized_data/<normalization_id>/<run datetime>/``. One ``normalization`` row per run holds one hash over the
sorted per-file hashes.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import datetime
from typing import Any
from uuid import UUID

import structlog
from common.storage_paths import normalized_data_key
from db.connector_registry import ConnectorRegistry

from usep.core.ids import new_id
from usep.ingestion.domain.raw_object import canonicalize, content_hash
from usep.ingestion.normalize.classify import classify
from usep.ingestion.normalize.redact import mask_payload
from usep.ingestion.ports.key_store import KeyEncryptionPort
from usep.ingestion.ports.object_store import ObjectStorePort
from usep.ingestion.raw.envelope import open_envelope, parse, seal
from usep.ingestion.raw.crypto import generate_data_key

logger = structlog.get_logger(__name__)

CONCURRENCY = 8


class NormalizeJob:
    def __init__(self, registry: ConnectorRegistry, object_store: ObjectStorePort, key_store: KeyEncryptionPort, tenant_id: UUID) -> None:
        self._registry = registry
        self._store = object_store
        self._keys = key_store
        self._tenant_id = tenant_id

    async def run(
        self, activity_id: UUID, source: str, landed: list[tuple[str, dict[str, Any]]], run_started_at: datetime,
    ) -> None:
        if not landed:
            return
        normalize_id = await self._registry.start_normalize(activity_id) or new_id()
        sem = asyncio.Semaphore(CONCURRENCY)
        results = await asyncio.gather(
            *(self._normalize_one(sem, normalize_id, source, run_started_at, key, acl) for key, acl in landed)
        )
        digests = [digest for digest, _, _ in results if digest]
        errors = [error for _, _, error in results if error]
        await self._registry.finish_normalize(
            normalize_id,
            status="FAILED" if errors and not digests else "PASSED",
            details="; ".join(errors[:3]) or None,
            size=sum(size for _, size, _ in results),
            hash_key=content_hash(canonicalize(sorted(digests))) if digests else None,
        )

    async def _normalize_one(
        self,
        sem: asyncio.Semaphore,
        normalize_id: UUID | None,
        source: str,
        run_started_at: datetime,
        raw_key: str,
        acl: dict[str, Any],
    ) -> tuple[str | None, int, str | None]:
        async with sem:
            try:
                envelope = parse(await self._store.get(raw_key))
                data_key = await self._keys.unwrap(self._tenant_id, envelope.wrapped_key, envelope.kek_id)
                raw = json.loads(open_envelope(envelope, data_key, aad=raw_key.encode("utf-8")))
                counts: Counter[str] = Counter()
                masked = mask_payload(raw, counts)
                document = {
                    "source": source,
                    "raw_key": raw_key,
                    "label": classify(masked, acl, counts),
                    "masked": dict(counts),
                    "payload": masked,
                }
                canonical = canonicalize(document)
                out_key = normalized_data_key(normalize_id, run_started_at, raw_key.rsplit("/", 1)[-1])
                await self._store.put(out_key, await self._seal(canonical, out_key))
                return content_hash(canonical), len(canonical), None
            except Exception as exc:  # noqa: BLE001 -- one object's failure leaves the others normalized
                logger.warning("normalize.object_failed", object_key=raw_key, error=type(exc).__name__)
                return None, 0, f"{raw_key}: {type(exc).__name__}"

    async def _seal(self, plaintext: bytes, out_key: str) -> bytes:
        data_key = generate_data_key()
        wrapped, kek_id = await self._keys.wrap(self._tenant_id, data_key)
        return seal(plaintext, data_key, wrapped, kek_id, aad=out_key.encode("utf-8"))
