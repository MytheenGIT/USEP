from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from usep.ingestion.domain.raw_object import RawObjectRef


class InMemoryRawIndex:
    """Fake `RawIndexPort`. Never imported from production code."""

    def __init__(self) -> None:
        self._rows: dict[tuple[UUID, str, str, str, str], RawObjectRef] = {}

    @staticmethod
    def _key(
        tenant_id: UUID, source: str, scope_id: str, object_type: str, object_id: str, content_hash: str
    ) -> tuple:
        return (tenant_id, source, scope_id, object_type, object_id, content_hash)

    async def find(
        self,
        tenant_id: UUID,
        source: str,
        scope_id: str,
        object_type: str,
        object_id: str,
        content_hash: str,
    ) -> RawObjectRef | None:
        return self._rows.get(self._key(tenant_id, source, scope_id, object_type, object_id, content_hash))

    async def find_latest(
        self, tenant_id: UUID, source: str, scope_id: str, object_type: str, object_id: str
    ) -> RawObjectRef | None:
        versions = [
            ref
            for ref in self._rows.values()
            if (ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id)
            == (tenant_id, source, scope_id, object_type, object_id)
        ]
        return max(versions, key=lambda r: (r.imported_at, r.event_id), default=None)

    async def reassert(self, ref: RawObjectRef, *, event_id: UUID, at: datetime) -> RawObjectRef:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        updated = _replace(self._rows[key], event_id=event_id, imported_at=at, published_at=None)
        self._rows[key] = updated
        return updated

    async def insert_if_absent(self, ref: RawObjectRef) -> RawObjectRef:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        if key in self._rows:
            return self._rows[key]
        self._rows[key] = ref
        return ref

    async def revive(self, ref: RawObjectRef) -> RawObjectRef:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if existing is not None and existing.tombstoned_at is None:
            return existing
        self._rows[key] = ref
        return ref

    async def set_source_version(self, ref: RawObjectRef, source_version: str) -> None:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if existing is not None:
            self._rows[key] = _replace(existing, source_version=source_version)

    async def mark_published(self, ref: RawObjectRef) -> None:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if existing is not None and existing.published_at is None:
            self._rows[key] = _replace(existing, published_at=datetime.now(UTC))

    async def list_extant_by_scope(self, tenant_id: UUID, source: str, scope_id: str) -> list[RawObjectRef]:
        return [
            ref
            for ref in self._rows.values()
            if ref.tenant_id == tenant_id
            and ref.source == source
            and ref.scope_id == scope_id
            and ref.tombstoned_at is None
        ]

    async def list_unpublished_before(self, tenant_id: UUID, cutoff: datetime) -> list[RawObjectRef]:
        return [
            ref
            for ref in self._rows.values()
            if ref.tenant_id == tenant_id
            and ref.tombstoned_at is None
            and ref.published_at is None
            and ref.imported_at < cutoff
        ]

    async def mark_first_seen_extra(self, ref: RawObjectRef, *, at: datetime) -> None:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if existing is not None and existing.first_seen_extra_at is None:
            self._rows[key] = _replace(existing, first_seen_extra_at=at)

    async def clear_first_seen_extra(self, ref: RawObjectRef) -> None:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if existing is not None:
            self._rows[key] = _replace(existing, first_seen_extra_at=None)

    async def tombstone(self, ref: RawObjectRef, *, at: datetime) -> None:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if existing is not None:
            self._rows[key] = _replace(existing, tombstoned_at=at, wrapped_dek=None)

    async def touch_unpublished(self, ref: RawObjectRef, *, at: datetime) -> bool:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if existing is None or existing.published_at is not None or existing.tombstoned_at is not None:
            return False
        self._rows[key] = _replace(existing, imported_at=at)
        return True

    async def tombstone_unpublished_before(
        self, ref: RawObjectRef, *, cutoff: datetime, at: datetime
    ) -> bool:
        key = self._key(
            ref.tenant_id, ref.source, ref.scope_id, ref.object_type, ref.object_id, ref.content_hash
        )
        existing = self._rows.get(key)
        if (
            existing is None
            or existing.published_at is not None
            or existing.tombstoned_at is not None
            or existing.imported_at >= cutoff
        ):
            return False
        self._rows[key] = _replace(existing, tombstoned_at=at, wrapped_dek=None)
        return True

    def all_refs(self) -> list[RawObjectRef]:
        return list(self._rows.values())


def _replace(ref: RawObjectRef, **changes: object) -> RawObjectRef:
    from dataclasses import replace

    return replace(ref, **changes)  # type: ignore[arg-type]
