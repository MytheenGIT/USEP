"""`QuarantinePort`, `DeadLetterPort` and `WorkItemPort`."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from usep.ingestion.domain.events import QuarantineRecord


class QuarantinePort(Protocol):
    """Holds objects that failed a rule."""

    async def quarantine(
        self,
        tenant_id: UUID,
        source: str,
        scope_id: str,
        object_type: str,
        object_id: str,
        record: QuarantineRecord,
    ) -> UUID:
        """Record a quarantined object and return the ID of its entry.

        An entry exists once per tenant, source, scope, type, object and reason code. Quarantining
        the same object for the same reason again, as every re-fetch or reconciliation pass does,
        returns the existing entry's ID and adds nothing.
        """


class DeadLetterPort(Protocol):
    """Holds objects whose retries were exhausted."""

    async def dead_letter(
        self,
        tenant_id: UUID,
        source: str,
        scope_id: str,
        object_type: str,
        object_id: str,
        reason: str,
    ) -> None:
        """Record an object as dead-lettered, with the reason.

        Idempotent: dead-lettering the same object again records nothing new.
        """


class WorkItemPort(Protocol):
    """Tracks the retry state of each object."""

    async def bump(
        self,
        tenant_id: UUID,
        source: str,
        scope_id: str,
        object_type: str,
        object_id: str,
        *,
        reason: str,
    ) -> int:
        """Count one more failed run for this object, and return the total so far."""

    async def retain(self, tenant_id: UUID, source: str, scope_id: str, keep: set[tuple[str, str]]) -> None:
        """Keep the failed-run counts of the objects in `keep` (type, id) and forget every other count of the scope.

        Called on each run with the objects still blocking it: an object that resolved, or was not fetched, starts its
        count again, so the count is of consecutive failures.
        """

    async def upsert(
        self,
        tenant_id: UUID,
        source: str,
        scope_id: str,
        object_type: str,
        object_id: str,
        *,
        status: str,
        attempts: int,
        retry_at: datetime | None = None,
        last_reason: str = "",
    ) -> None:
        """Create or update the retry state of an object."""
