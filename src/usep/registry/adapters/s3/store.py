"""Object-store registry adapter (S3 or an S3-compatible store). The client is injected (for example a boto3 S3
client built by the runtime); nothing here imports an SDK, so the module loads without one.

Put-if-absent uses a conditional write (`IfNoneMatch="*"`); a refused write is read back so a repeat of the same bytes
is accepted and different bytes raise ObjectExists. Any other client error is RegistryUnavailable (the client then
serves the last good version). Not run against a real bucket.
"""
from __future__ import annotations

from typing import Any

from usep.registry.manifest import safe_path
from usep.registry.ports import ObjectExists, RegistryUnavailable

_PRECONDITION = {"PreconditionFailed", "ConditionalRequestConflict", "412"}
_MISSING = {"NoSuchKey", "404", "NotFound"}


def _code(exc: Exception) -> str | None:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code"))
    return None


class ObjectRegistryStore:
    def __init__(self, client: Any, bucket: str, prefix: str = "") -> None:
        self._client, self._bucket = client, bucket
        self._prefix = prefix.rstrip("/") + "/" if prefix else ""

    def put_if_absent(self, key: str, content: bytes) -> bool:
        full = self._prefix + safe_path(key)
        try:
            self._client.put_object(Bucket=self._bucket, Key=full, Body=content, IfNoneMatch="*")
            return True
        except Exception as exc:  # noqa: BLE001 - SDK errors are typed by code, not class, without importing the SDK
            if _code(exc) not in _PRECONDITION:
                raise RegistryUnavailable(f"registry bucket {self._bucket}: {exc}") from exc
        if self.get(key) != content:
            raise ObjectExists(f"{key} already holds different content; registry objects are never overwritten")
        return False

    def get(self, key: str) -> bytes | None:
        full = self._prefix + safe_path(key)
        try:
            return self._client.get_object(Bucket=self._bucket, Key=full)["Body"].read()
        except Exception as exc:  # noqa: BLE001
            if _code(exc) in _MISSING:
                return None
            raise RegistryUnavailable(f"registry bucket {self._bucket}: {exc}") from exc

    def list(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token = None
        try:
            while True:
                kwargs = {"Bucket": self._bucket, "Prefix": self._prefix + prefix}
                if token:
                    kwargs["ContinuationToken"] = token
                page = self._client.list_objects_v2(**kwargs)
                keys += [o["Key"][len(self._prefix):] for o in page.get("Contents", [])]
                if not page.get("IsTruncated"):
                    break
                token = page.get("NextContinuationToken")
        except Exception as exc:  # noqa: BLE001
            raise RegistryUnavailable(f"registry bucket {self._bucket}: {exc}") from exc
        return sorted(keys)
