"""AWS KMS signer for registry releases. AWS-specific, so it lives in an adapter; the port (`Signer`) and verification are in `usep.registry.signing`."""
from __future__ import annotations

from typing import Any

from cryptography.hazmat.primitives import serialization

from usep.registry.signing import ECDSA


class KmsSigner:
    """AWS KMS asymmetric key, key spec ECC_NIST_P256, usage SIGN_VERIFY. The client is injected (boto3 'kms')."""
    alg = ECDSA

    def __init__(self, client: Any, key_arn: str) -> None:
        self._kms, self.key_id = client, key_arn

    def sign(self, data: bytes) -> bytes:
        r = self._kms.sign(KeyId=self.key_id, Message=data, MessageType="RAW", SigningAlgorithm="ECDSA_SHA_256")
        return r["Signature"]                                           # DER encoded, which is what verify() expects

    def public_pem(self) -> str:
        der = self._kms.get_public_key(KeyId=self.key_id)["PublicKey"]
        return serialization.load_der_public_key(der).public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
