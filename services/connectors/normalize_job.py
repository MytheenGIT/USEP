"""The normalize step: after a sync stores its raw objects, each one is decrypted, has its secrets and restricted personal
data masked, gets a sensitivity label, and is written back as plain JSON under
``normalize_id/<tenant_id>/<normalize_id>/<object_id>.json``. Only the masked content is written: secrets and
restricted personal data are replaced by ``[REDACTED:<NAME>]``, so the file is readable but not raw. One ``normalize``
row per run holds one hash over the sorted file hashes.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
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
from usep.ingestion.raw.sealed import open_stored

logger = structlog.get_logger(__name__)

CONCURRENCY = 8


async def read_raw_object(store: ObjectStorePort, keys: KeyEncryptionPort, tenant_id: UUID, object_key: str) -> dict:
    """The decrypted JSON of one raw object. Raises FileNotFoundError when the object is gone (deleted or never written)."""
    try:
        blob = await store.get(object_key)
    except FileNotFoundError as exc:
        raise LookupError("no readable raw object with that key (unknown, or erased)") from exc
    return json.loads(await open_stored(blob, object_key, tenant_id, keys))


def _unique_names(object_keys: list[str]) -> list[str]:
    """The file name of each raw key (``raw_id/.../<object_id>.json``, without ``.json``), with ``-2``, ``-3`` ...
    added when two objects in one run share a name, so no normalized file overwrites another."""
    seen: Counter[str] = Counter()
    names = []
    for key in object_keys:
        base = key.rsplit("/", 1)[-1].removesuffix(".json")
        seen[base] += 1
        names.append(base if seen[base] == 1 else f"{base}-{seen[base]}")
    return names


class NormalizeJob:
    def __init__(
        self,
        registry: ConnectorRegistry,
        object_store: ObjectStorePort,
        key_store: KeyEncryptionPort,
        tenant_id: UUID,
        readable_dir: Path | None = None,  # when set, each normalized file is also written here, for reading locally
    ) -> None:
        self._registry = registry
        self._store = object_store
        self._keys = key_store
        self._tenant_id = tenant_id
        self._readable_dir = readable_dir

    async def run(self, activity_row_id: UUID, source: str, landed: list[tuple[str, dict[str, Any]]]) -> None:
        if not landed:
            return
        normalize_id = await self._registry.start_normalize(activity_row_id)
        names = _unique_names([key for key, _ in landed])
        sem = asyncio.Semaphore(CONCURRENCY)
        results = await asyncio.gather(
            *(self._normalize_one(sem, normalize_id, name, source, key, acl) for name, (key, acl) in zip(names, landed, strict=True))
        )
        digests = [digest for digest, _, _ in results if digest]
        errors = [error for _, _, error in results if error]
        await self._registry.finish_normalize(
            normalize_id,
            status="FAILED" if errors and not digests else "SUCCESS",
            details="; ".join(errors[:3]) or None,
            size=sum(size for _, size, _ in results),
            hash_key=content_hash(canonicalize(sorted(digests))),
        )

    def _write_readable(self, normalize_id: UUID | None, name: str, data: bytes) -> None:
        """A local copy under output/normalized/<normalize id>/, so the normalized files can be read without S3.
        Each file names its raw object (``object_key``), so you can see which raw data it came from. Never fails the run."""
        if self._readable_dir is None:
            return
        try:
            folder = self._readable_dir / str(normalize_id)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{name}.json").write_bytes(data)
        except OSError as exc:
            logger.warning("normalize.readable_copy_failed", name=name, error=type(exc).__name__)

    async def _normalize_one(
        self,
        sem: asyncio.Semaphore,
        normalize_id: UUID | None,
        name: str,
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
                pretty = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")  # readable; the hash is of the canonical form
                await self._store.put(f"normalize_id/{self._tenant_id}/{normalize_id}/{name}.json", pretty)
                self._write_readable(normalize_id, name, pretty)
                return content_hash(canonical), len(canonical), None
            except Exception as exc:  # noqa: BLE001 -- one object's failure leaves the others normalized
                logger.warning("normalize.object_failed", object_key=object_key, error=type(exc).__name__)
                return None, 0, f"{object_key}: {type(exc).__name__}"
