"""ECDSA P-256 with SHA-256 using the `cryptography` package: the offline verifier and the development signer.

- `EcdsaVerifier` checks a DER signature over a SHA-256 digest with a PEM public key from the trust store. It is the
  verifier for production too: a KMS ECC_NIST_P256 key signing with ECDSA_SHA_256 gives the same signature form.
- `LocalKeySigner` signs with a P-256 private key in a local PEM file. Development and tests only; the key file must
  never be committed (generate it in a temporary or user folder). Production signs through `adapters/kms`.
"""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed

from usep.registry.ports import ALGORITHM_ECDSA_P256_SHA256, RegistryError


def _prehashed() -> ec.ECDSA:
    return ec.ECDSA(Prehashed(hashes.SHA256()))


class EcdsaVerifier:
    def verify(self, algorithm: str, public_key_pem: str, digest: bytes, signature: bytes) -> bool:
        if algorithm != ALGORITHM_ECDSA_P256_SHA256 or len(digest) != 32:
            return False
        try:
            key = serialization.load_pem_public_key(public_key_pem.encode("ascii"))
            if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
                return False
            key.verify(signature, digest, _prehashed())
            return True
        except (InvalidSignature, ValueError, TypeError, UnicodeEncodeError):
            return False


def generate_key_file(path: str | Path) -> str:
    """Write a new P-256 private key (PEM, unencrypted, development only) to `path`, which must not exist. Returns the
    public key PEM for the trust store."""
    path = Path(path)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    return public_pem(key.public_key())


def public_pem(key: ec.EllipticCurvePublicKey) -> str:
    return key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")


class LocalKeySigner:
    algorithm = ALGORITHM_ECDSA_P256_SHA256

    def __init__(self, key_path: str | Path, key_id: str) -> None:
        data = Path(key_path).read_bytes()
        key = serialization.load_pem_private_key(data, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise RegistryError("the development signing key must be an ECDSA P-256 private key")
        self._key, self.key_id = key, key_id

    def public_key_pem(self) -> str:
        return public_pem(self._key.public_key())

    def sign_digest(self, digest: bytes) -> bytes:
        if len(digest) != 32:
            raise RegistryError("sign_digest takes a 32-byte SHA-256 digest")
        return self._key.sign(digest, _prehashed())
