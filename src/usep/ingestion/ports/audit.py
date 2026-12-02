"""`AuditPort`: records one audit event. Matches the connectors branch's
`AuditWriter` Protocol exactly: `record(event: AuditEvent) -> None`. `tenant_id`
and `run_id` (used as `trace_id`) are bound at adapter construction, not passed
per call.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field


class AuditEvent(BaseModel):
    source: str
    action: str
    status: str
    at: datetime
    details: dict[str, Any] = {}
    # The SHA-256 of the stored object. It is checked as a digest (64 lowercase hex), not by the detector, and it
    # is a field of its own so that a digest-shaped value in `details` is still screened.
    content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class AuditPort(Protocol):
    async def record(self, event: AuditEvent) -> None:
        """`event.details` holds counts and identifiers only — never matched
        sensitive values or secrets."""
        ...
