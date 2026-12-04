"""In-memory registry store (tests and local work). `available = False` makes every call raise RegistryUnavailable."""
from __future__ import annotations

import threading

from usep.registry.manifest import safe_path
from usep.registry.ports import ObjectExists, RegistryUnavailable


class MemoryRegistryStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.objects: dict[str, bytes] = {}
        self.available = True

    def _up(self) -> None:
        if not self.available:
            raise RegistryUnavailable("registry store unreachable (memory store switched off)")

    def put_if_absent(self, key: str, content: bytes) -> bool:
        self._up()
        safe_path(key)
        with self._lock:
            have = self.objects.get(key)
            if have is not None:
                if have != content:
                    raise ObjectExists(f"{key} already holds different content; registry objects are never overwritten")
                return False
            self.objects[key] = bytes(content)
            return True

    def get(self, key: str) -> bytes | None:
        self._up()
        with self._lock:
            return self.objects.get(key)

    def list(self, prefix: str) -> list[str]:
        self._up()
        with self._lock:
            return sorted(k for k in self.objects if k.startswith(prefix))
