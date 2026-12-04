"""Production release signer: a cloud KMS asymmetric key (AWS KMS key spec ECC_NIST_P256, algorithm ECDSA_SHA_256).

The KMS client is injected (for example `boto3.client("kms")` built by the runtime with the workload role); this module
imports no SDK. The key is named by `pack.signing_key_ref` (a key ARN or alias), never by key material, and the private
key never leaves the KMS. KMS returns a DER-encoded ECDSA signature, which `EcdsaVerifier` checks offline with the public
key from the trust store (`public_key_pem()` gives the row to add). Not run against a real KMS.
"""
from __future__ import annotations

import base64
from typing import Any

from usep.registry.ports import ALGORITHM_ECDSA_P256_SHA256, RegistryError, RegistryUnavailable

KMS_SIGNING_ALGORITHM = "ECDSA_SHA_256"
KMS_KEY_SPEC = "ECC_NIST_P256"


class KmsReleaseSigner:
    algorithm = ALGORITHM_ECDSA_P256_SHA256

    def __init__(self, client: Any, key_ref: str, key_id: str | None = None) -> None:
        if not key_ref:
            raise RegistryError("pack.signing_key_ref is not set")
        self._client, self._key_ref = client, key_ref
        self.key_id = key_id or key_ref

    @classmethod
    def from_config(cls, config, key: str, *, client: Any, **_: object) -> "KmsReleaseSigner":
        return cls(client, str(config.require("pack.signing_key_ref")), config.get(f"{key}.key_id"))

    def sign_digest(self, digest: bytes) -> bytes:
        if len(digest) != 32:
            raise RegistryError("sign_digest takes a 32-byte SHA-256 digest")
        try:
            response = self._client.sign(KeyId=self._key_ref, Message=digest, MessageType="DIGEST",
                                         SigningAlgorithm=KMS_SIGNING_ALGORITHM)
        except Exception as exc:  # noqa: BLE001 - SDK errors without importing the SDK
            raise RegistryUnavailable(f"KMS sign failed for {self._key_ref}: {exc}") from exc
        if response.get("SigningAlgorithm", KMS_SIGNING_ALGORITHM) != KMS_SIGNING_ALGORITHM:
            raise RegistryError("KMS signed with an unexpected algorithm")
        return bytes(response["Signature"])

    def public_key_pem(self) -> str:
        """The PEM public key of the KMS key, after checking its spec and usage (for the trust store row)."""
        response = self._client.get_public_key(KeyId=self._key_ref)
        spec = response.get("KeySpec") or response.get("CustomerMasterKeySpec")
        if spec != KMS_KEY_SPEC or response.get("KeyUsage") != "SIGN_VERIFY" \
                or KMS_SIGNING_ALGORITHM not in response.get("SigningAlgorithms", []):
            raise RegistryError(f"KMS key {self._key_ref} is not an {KMS_KEY_SPEC} SIGN_VERIFY key with {KMS_SIGNING_ALGORITHM}")
        body = base64.b64encode(bytes(response["PublicKey"])).decode("ascii")
        lines = [body[i:i + 64] for i in range(0, len(body), 64)]
        return "-----BEGIN PUBLIC KEY-----\n" + "\n".join(lines) + "\n-----END PUBLIC KEY-----\n"
