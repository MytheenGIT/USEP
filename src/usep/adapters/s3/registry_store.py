"""Registry store on S3 (conditional puts). AWS-specific, so it lives in an adapter; the port and the local store are in `usep.registry.store`."""
from __future__ import annotations

from typing import Any

from usep.registry.errors import RegistryError
from usep.registry.store import _safe


class S3RegistryStore:
    def __init__(self, client: Any, bucket: str, prefix: str = "registry") -> None:
        self._s3, self._bucket, self._prefix = client, bucket, prefix.strip("/")

    def _k(self, key: str) -> str:
        return f"{self._prefix}/{_safe(key)}"

    def put_if_absent(self, key: str, body: bytes) -> bool:
        try:
            self._s3.put_object(Bucket=self._bucket, Key=self._k(key), Body=body, ServerSideEncryption="aws:kms", IfNoneMatch="*")
            return True
        except Exception as exc:                                       # noqa: BLE001
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in {"PreconditionFailed", "412", "ConditionalRequestConflict"}:
                return False
            raise RegistryError(f"cannot write {key}: {exc}") from exc

    def get(self, key: str) -> bytes | None:
        try:
            return self._s3.get_object(Bucket=self._bucket, Key=self._k(key))["Body"].read()
        except Exception as exc:                                       # noqa: BLE001
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in {"NoSuchKey", "404"}:
                return None
            raise RegistryError(f"cannot read {key}: {exc}") from exc

    def list(self, prefix: str) -> list[str]:
        out: list[str] = []
        after = ""
        full = self._k(prefix)
        while True:
            kw = {"Bucket": self._bucket, "Prefix": full, "MaxKeys": 1000}
            if after:
                kw["StartAfter"] = after
            got = self._s3.list_objects_v2(**kw).get("Contents", [])
            out += [c["Key"][len(self._prefix) + 1:] for c in got]
            if len(got) < 1000:
                return out
            after = got[-1]["Key"]
