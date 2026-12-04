"""A sealed object: one JSON header line with the wrapped data key, then the AES-256-GCM ciphertext. The key is
wrapped per tenant, so the object is readable only through the key store, and deleting the object erases its data."""

from __future__ import annotations

import base64
import json
from uuid import UUID

from usep.ingestion.ports.key_store import KeyEncryptionPort
from usep.ingestion.raw.crypto import decrypt, encrypt, generate_data_key, pack, unpack


def _aad(object_key: str, tenant_id: UUID) -> bytes:
    return object_key.encode("utf-8") + str(tenant_id).encode("utf-8")


async def seal(plaintext: bytes, object_key: str, tenant_id: UUID, keys: KeyEncryptionPort) -> bytes:
    data_key = generate_data_key()
    wrapped, kek_id = await keys.wrap(tenant_id, data_key)
    header = json.dumps({"kek_id": kek_id, "wrapped_dek": base64.b64encode(wrapped).decode()}).encode("utf-8")
    return header + b"\n" + pack(encrypt(plaintext, data_key, aad=_aad(object_key, tenant_id)))


async def open_sealed(blob: bytes, object_key: str, tenant_id: UUID, keys: KeyEncryptionPort) -> bytes:
    header_line, _, body = blob.partition(b"\n")
    header = json.loads(header_line)
    data_key = await keys.unwrap(tenant_id, base64.b64decode(header["wrapped_dek"]), header["kek_id"])
    return decrypt(unpack(body), data_key, aad=_aad(object_key, tenant_id))


async def open_stored(blob: bytes, object_key: str, tenant_id: UUID, keys: KeyEncryptionPort) -> bytes:
    """The plain JSON of a stored raw object, whichever way it was stored. A plain object is canonical JSON, which has
    no line break; a sealed one always has its header line, which ends in one."""
    if b"\n" not in blob:
        return blob
    return await open_sealed(blob, object_key, tenant_id, keys)
