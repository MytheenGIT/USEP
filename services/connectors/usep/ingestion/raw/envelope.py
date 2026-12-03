"""The JSON file the service writes for a raw or normalized object: a JSON document whose payload is encrypted.

Each file holds the AES-256-GCM ciphertext of the object, the nonce, the wrapped data key and the id of the key
that wrapped it. Reading needs the key store to unwrap the data key, so the file alone reveals nothing.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

from usep.ingestion.raw.crypto import EncryptedPayload, decrypt, encrypt

ENVELOPE_VERSION = 1


@dataclass(frozen=True, slots=True)
class Envelope:
    kek_id: str
    wrapped_key: bytes
    payload: EncryptedPayload


def seal(plaintext: bytes, data_key: bytes, wrapped_key: bytes, kek_id: str, *, aad: bytes) -> bytes:
    payload = encrypt(plaintext, data_key, aad=aad)
    doc = {
        "version": ENVELOPE_VERSION,
        "kek_id": kek_id,
        "wrapped_key": base64.b64encode(wrapped_key).decode("ascii"),
        "nonce": base64.b64encode(payload.nonce).decode("ascii"),
        "ciphertext": base64.b64encode(payload.ciphertext).decode("ascii"),
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")


def parse(blob: bytes) -> Envelope:
    doc = json.loads(blob)
    if doc.get("version") != ENVELOPE_VERSION:
        raise ValueError(f"unsupported envelope version {doc.get('version')!r}")
    return Envelope(
        kek_id=doc["kek_id"],
        wrapped_key=base64.b64decode(doc["wrapped_key"]),
        payload=EncryptedPayload(
            nonce=base64.b64decode(doc["nonce"]),
            ciphertext=base64.b64decode(doc["ciphertext"]),
        ),
    )


def open_envelope(envelope: Envelope, data_key: bytes, *, aad: bytes) -> bytes:
    return decrypt(envelope.payload, data_key, aad=aad)
