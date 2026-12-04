"""The canonical-JSON hashing and key scheme for raw objects."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import quote
from uuid import UUID


def canonicalize(payload: Any) -> bytes:
    """Sorted keys, UTF-8, no insignificant whitespace."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(canonical_bytes: bytes) -> str:
    return hashlib.sha256(canonical_bytes).hexdigest()


def index_key(
    tenant_id: UUID, source: str, scope_id: str, object_type: str, object_id: str, content_hash_hex: str
) -> str:
    """`raw_data/{tenant_id}/_index/{source}/{scope}/{object_type}/{object_id}/{content_hash}.json`.

    A small marker, not the data: its content is the data object's key. An object whose marker exists has these exact
    bytes already stored, so the writer skips it. Scope and object id are percent-encoded to one path segment each.
    """
    return (
        f"raw_data/{tenant_id}/_index/{source}/{quote(scope_id, safe='')}/{object_type}/"
        f"{quote(object_id, safe='')}/{content_hash_hex}.json"
    )


def raw_data_key(tenant_id: UUID, connector_id: object, activity_id: object, run_stamp: str, object_id: str) -> str:
    """`raw_data/{tenant_id}/{connector_id}/{activity_id}/{run_stamp}/{object_id}.json`.

    One folder per connector, per sync run (``run_stamp`` is the run's start time in hex milliseconds, 12 digits, so
    folders sort by time). ``connector_id`` is ``none`` outside the console. The object id is percent-encoded, so a
    source id holding ``/`` stays one file name.
    """
    return f"raw_data/{tenant_id}/{connector_id}/{activity_id}/{run_stamp}/{quote(object_id, safe='')}.json"
