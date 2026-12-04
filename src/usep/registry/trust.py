"""Trust store and signature documents: offline verification of a release signature (C-06, C-07; ADR-04 spirit, ADR-14).

Proposals [P] (S5-24):
- The trust store is a YAML file committed to Git (`config/registry/ontology-trust-store.yaml`). Each key has a
  `key_id`, an `algorithm` (only ECDSA_P256_SHA256), a PEM public key, a `status` (active or revoked), an optional
  `not_after` (UTC ISO 8601) and a `purpose` (ontology-release). Adding or revoking a key is a reviewed pull request.
- A release may carry several signatures (one file per key, write-once), so rotation is a counter-signature by the new
  key: nothing is overwritten. A release verifies when at least one signature by an active, unexpired, trusted key
  verifies. A signature by a revoked, expired or unknown key counts for nothing.
- An expired key verifies nothing from the moment `not_after` passes (the signing time is the signer's own claim and is
  not trusted); releases are counter-signed before a key expires.
"""
from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from usep.core.clock import from_iso
from usep.registry.ports import ALGORITHM_ECDSA_P256_SHA256, RegistryError, ReleaseSigner, SignatureVerifier

TRUST_FORMAT = "usep.registry.trust/1"
SIGNATURE_FORMAT = "usep.ontology.signature/1"
PURPOSE = "ontology-release"
_STATUSES = ("active", "revoked")


@dataclass(frozen=True)
class TrustedKey:
    key_id: str
    algorithm: str
    public_key_pem: str
    status: str
    not_after: float | None
    purpose: str


class TrustStore:
    def __init__(self, keys: Iterable[TrustedKey]) -> None:
        self.keys: dict[str, TrustedKey] = {}
        for k in keys:
            if k.key_id in self.keys:
                raise RegistryError(f"trust store: key {k.key_id} listed twice")
            self.keys[k.key_id] = k

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TrustStore":
        if data.get("format", TRUST_FORMAT) != TRUST_FORMAT:
            raise RegistryError(f"trust store: unknown format {data.get('format')!r}")
        keys = []
        for i, row in enumerate(data.get("keys") or []):
            where = f"trust store keys[{i}]"
            if not isinstance(row, Mapping) or not row.get("key_id") or not row.get("public_key_pem"):
                raise RegistryError(f"{where}: key_id and public_key_pem are required")
            status = str(row.get("status", ""))
            if status not in _STATUSES:
                raise RegistryError(f"{where}: status must be active or revoked")
            if row.get("algorithm") != ALGORITHM_ECDSA_P256_SHA256:
                raise RegistryError(f"{where}: algorithm must be {ALGORITHM_ECDSA_P256_SHA256}")
            not_after = row.get("not_after")
            try:
                expiry = from_iso(str(not_after)) if not_after else None
            except ValueError as exc:
                raise RegistryError(f"{where}: not_after must be UTC ISO 8601 with milliseconds") from exc
            keys.append(TrustedKey(str(row["key_id"]), str(row["algorithm"]), str(row["public_key_pem"]), status, expiry,
                                   str(row.get("purpose", PURPOSE))))
        return cls(keys)

    @classmethod
    def load(cls, path: str | Path) -> "TrustStore":
        path = Path(path)
        if not path.is_file():
            raise RegistryError(f"trust store not found: {path}")
        return cls.from_dict(yaml.safe_load(path.read_text(encoding="utf-8")) or {})

    def usable(self, key_id: str, now: float) -> tuple[TrustedKey | None, str | None]:
        """The key if it may verify now, else the reason it may not."""
        key = self.keys.get(key_id)
        if key is None:
            return None, f"unknown key {key_id}"
        if key.status != "active":
            return None, f"key {key_id} is revoked"
        if key.not_after is not None and now > key.not_after:
            return None, f"key {key_id} expired"
        if key.purpose != PURPOSE:
            return None, f"key {key_id} is not for {PURPOSE}"
        return key, None


def trust_entry(key_id: str, public_key_pem: str, *, not_after: str | None = None) -> dict[str, Any]:
    """A trust store row for a new key (what `python -m usep.registry keygen` prints)."""
    return {"key_id": key_id, "algorithm": ALGORITHM_ECDSA_P256_SHA256, "status": "active", "not_after": not_after,
            "purpose": PURPOSE, "public_key_pem": public_key_pem}


def sign_manifest(ref: str, manifest_digest: bytes, signer: ReleaseSigner, signed_at: str) -> bytes:
    """A signature document for one release, as canonical JSON bytes."""
    if signer.algorithm != ALGORITHM_ECDSA_P256_SHA256:
        raise RegistryError(f"signer algorithm {signer.algorithm} is not {ALGORITHM_ECDSA_P256_SHA256}")
    value = signer.sign_digest(manifest_digest)
    doc = {"format": SIGNATURE_FORMAT, "release": ref, "manifest_sha256": manifest_digest.hex(), "key_id": signer.key_id,
           "algorithm": signer.algorithm, "signature": base64.b64encode(value).decode("ascii"), "signed_at": signed_at}
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")


def verify_signatures(ref: str, manifest_digest: bytes, signature_docs: Iterable[bytes], trust: TrustStore,
                      verifier: SignatureVerifier, now: float) -> str:
    """The key id of the first signature that verifies. Raises RegistryError naming every reason otherwise."""
    reasons: list[str] = []
    for raw in signature_docs:
        try:
            doc = json.loads(raw.decode("utf-8"))
            if doc.get("format") != SIGNATURE_FORMAT or doc.get("release") != ref:
                reasons.append("a signature for another release or format")
                continue
            if doc.get("manifest_sha256") != manifest_digest.hex():
                reasons.append(f"signature by {doc.get('key_id')} covers another manifest")
                continue
            key, why = trust.usable(str(doc.get("key_id")), now)
            if key is None:
                reasons.append(str(why))
                continue
            if doc.get("algorithm") != key.algorithm:
                reasons.append(f"signature by {key.key_id} names algorithm {doc.get('algorithm')}")
                continue
            value = base64.b64decode(str(doc.get("signature", "")), validate=True)
        except (ValueError, UnicodeDecodeError, binascii.Error, AttributeError):
            reasons.append("an unreadable signature document")
            continue
        if verifier.verify(key.algorithm, key.public_key_pem, manifest_digest, value):
            return key.key_id
        reasons.append(f"bad signature by {key.key_id}")
    raise RegistryError(f"release {ref} has no valid signature: {'; '.join(reasons) or 'unsigned'}")
