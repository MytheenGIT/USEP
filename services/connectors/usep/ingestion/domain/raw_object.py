"""The canonical-JSON hashing and key scheme for raw objects."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID


def canonicalize(payload: Any) -> bytes:
    """Sorted keys, UTF-8, no insignificant whitespace."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(canonical_bytes: bytes) -> str:
    return hashlib.sha256(canonical_bytes).hexdigest()


def object_key(
    tenant_id: UUID,
    source: str,
    scope_id: str,
    object_type: str,
    object_id: str,
    content_hash_hex: str,
) -> str:
    """`raw/{tenant_id}/{source}/{scope_id}/{object_type}/{object_id}/{content_hash}.json`.

    No `connector_activity_id` in the key — the same object fetched again in a later run resolves
    to the same prefix; only a changed content hash produces a new, distinct key,
    so the old object is kept rather than silently overwritten, and "skip if
    unchanged" dedupes across runs.
    """
    return f"raw/{tenant_id}/{source}/{scope_id}/{object_type}/{object_id}/{content_hash_hex}.json"


def raw_data_key(
    connector_id: int, connector_activity_id: int, object_type: str, object_id: str, content_hash_hex: str
) -> str:
    """`raw_data/{connector_id}/{connector_activity_id}/{object_type}-{object id hash}-{content_hash}.json`.

    The layout of the new data model: one folder per connector, one per read of it. Not used by the writer yet; it
    switches over when connectors and their activities are rows in Postgres. The object id is hashed because a
    source's id may hold `/` or be very long, and it is in the name so two objects read in one activity never share
    a key.
    """
    id_hash = hashlib.sha256(object_id.encode("utf-8")).hexdigest()[:16]
    return f"raw_data/{connector_id}/{connector_activity_id}/{object_type}-{id_hash}-{content_hash_hex}.json"
