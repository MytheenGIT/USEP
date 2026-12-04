"""`ObjectStorePort`: raw-object byte storage (section 5.2, 5.5). Each object carries its own wrapped data key
(see usep/ingestion/raw/sealed.py), so the store is the only record of what was written."""

from __future__ import annotations

from typing import Protocol


class ObjectStorePort(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def exists(self, key: str) -> bool: ...

    async def list_keys(self, prefix: str) -> list[str]: ...

    async def delete(self, key: str) -> None:
        """Removes one object. Missing keys are ignored."""
        ...
