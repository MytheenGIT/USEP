"""In-memory audit store for tests. `fail=True` makes every write raise, to simulate an outage."""

from __future__ import annotations

from uuid import UUID

from usep.observability.audit import ChainRecord


class InMemoryAuditStore:
    """Holds records in a list and refuses a duplicate `chain_seq` per tenant, like the real store."""

    def __init__(self, *, fail: bool = False) -> None:
        """Start empty. With `fail`, every append raises `ConnectionError`."""
        self.rows: list[ChainRecord] = []
        self.fail = fail

    async def last(self, tenant_id: UUID) -> ChainRecord | None:
        """Return the record with the highest `chain_seq` for the tenant."""
        rows = [r for r in self.rows if r.tenant_id == tenant_id]
        return max(rows, key=lambda r: r.chain_seq, default=None)

    async def append(self, record: ChainRecord) -> None:
        """Append, or fail if the store is down or the sequence number is taken."""
        if self.fail:
            raise ConnectionError("audit store unreachable")
        if any(r.tenant_id == record.tenant_id and r.chain_seq == record.chain_seq for r in self.rows):
            raise ValueError("chain_seq already written")
        self.rows.append(record)

    async def list_for_tenant(self, tenant_id: UUID) -> list[ChainRecord]:
        """Return the tenant's records."""
        return [r for r in self.rows if r.tenant_id == tenant_id]
