"""Ports of the ontology registry (C-06) and pack signing (C-07). Domain code imports these, never an adapter.

Proposals [P] (build record S5-24): the registry is an object store with put-if-absent writes, so a release is never
overwritten and a pin record is never changed; the signer signs a SHA-256 digest and names its key and algorithm, so
verification is offline against the trust store and needs no call to the key service.
"""
from __future__ import annotations

from typing import Protocol

from usep.core.errors import ConfigError

ALGORITHM_ECDSA_P256_SHA256 = "ECDSA_P256_SHA256"   # the only algorithm accepted (CLAUDE.md: no Ed25519 for seals)


class RegistryError(ConfigError):
    """The registry refused or could not prove something: a bad signature, an unknown, revoked or expired key, a
    tampered file, a missing release, an invalid pin. Callers fail closed (LLD 2.3; ADR-14). A ConfigError, so the
    ontology release watch (`OntologyConfigCache`) refuses the release and keeps what is in force."""


class RegistryUnavailable(RegistryError):
    """The registry could not be reached or read. The client then serves the last good verified version (LLD 2.3)."""


class ObjectExists(RegistryError):
    """A put-if-absent write found different bytes under the key: releases and pin records are never overwritten."""


class RegistryStore(Protocol):
    """Write-once object store for releases and pin records. Keys are `/`-separated relative paths."""

    def put_if_absent(self, key: str, content: bytes) -> bool:
        """Store `content` once. True if written now; False if the same bytes were already there (a repeat).
        Different bytes under the key raise ObjectExists. An unreachable store raises RegistryUnavailable."""
        ...

    def get(self, key: str) -> bytes | None:
        """The bytes under `key`, or None if absent. Raises RegistryUnavailable if the store cannot be read."""
        ...

    def list(self, prefix: str) -> list[str]:
        """Every key that starts with `prefix`, sorted. Raises RegistryUnavailable rather than return a partial list."""
        ...


class ReleaseSigner(Protocol):
    """Signs a release manifest digest. Production: a cloud KMS asymmetric key; development: a local key file."""

    key_id: str
    algorithm: str

    def sign_digest(self, digest: bytes) -> bytes:
        """A signature (DER-encoded ECDSA) over the 32-byte SHA-256 `digest`."""
        ...


class SignatureVerifier(Protocol):
    """Checks a signature with a public key from the trust store. Offline: no key service call."""

    def verify(self, algorithm: str, public_key_pem: str, digest: bytes, signature: bytes) -> bool:
        """True only for a valid signature. False for anything else (wrong key, bad bytes, unknown algorithm). Never raises."""
        ...
