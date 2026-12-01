from __future__ import annotations

from uuid import UUID


class InMemoryWorkItems:
    """Fake `WorkItemPort`: counts failed runs per object. Never imported from production code."""

    def __init__(self) -> None:
        self._attempts: dict[tuple, int] = {}

    async def bump(
        self, tenant_id: UUID, source: str, scope_id: str, object_type: str, object_id: str, *, reason: str
    ) -> int:
        key = (tenant_id, source, scope_id, object_type, object_id)
        self._attempts[key] = self._attempts.get(key, 0) + 1
        return self._attempts[key]

    async def retain(self, tenant_id: UUID, source: str, scope_id: str, keep: set[tuple[str, str]]) -> None:
        for key in [
            k for k in self._attempts if k[:3] == (tenant_id, source, scope_id) and k[3:] not in keep
        ]:
            del self._attempts[key]
