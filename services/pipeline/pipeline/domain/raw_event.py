"""The message that says a raw object has been stored: what the SQS queue carries to the worker.

It mirrors the reference-only event the raw payload writer publishes (never the payload itself). The worker reads the
object through a `RawObjectReader`; nothing here knows how or where it is stored.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

OWNERS_ONLY = "owners-only"  # the writer's value until a source permission is mapped to a group (LLD 4.4)


@dataclass(frozen=True)
class RawObjectEvent:
    event_id: str  # the writer's idempotency key
    tenant_id: str  # UUID v7, checked when the message is parsed
    source: str  # jira | confluence | gitlab | ...
    scope_id: str
    object_type: str  # issue | page | merge_request | ...
    object_id: str
    object_key: str  # raw/{tenant}/{source}/{scope}/{object_type}/{object_id}/{content_hash}.json
    content_hash: str
    run_id: str
    checkpoint: str | None = None
    # anything but OWNERS_ONLY says the source permission is mapped; missing = not mapped
    acl_ref: str = OWNERS_ONLY
    source_acl: Mapping[str, Any] = field(
        default_factory=dict
    )  # what the connector harvested about who may read: project_key, security_level, space_key, visibility...

    @property
    def origin(self) -> str:
        """The stable name of the source object across its versions: every version's chunks share it."""
        return f"{self.source}/{self.object_type}/{self.object_id}"
