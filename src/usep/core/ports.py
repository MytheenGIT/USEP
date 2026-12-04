"""Ports for the sync-first ingestion slice (config/connections.yaml: source_connector,
metadata_store). Domain code imports these and nothing vendor-specific.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from usep.core.access import AccessScope, Decision, Requester

from usep.core.models import (
    Assertion,
    ChangePage,
    Conflict,
    CurrentValue,
    GraphEdge,
    EdgePage,
    GraphNode,
    OutboxEntry,
    OutboxRow,
    PinnedDecision,
    PublishAck,
    AuditCheck,
    AuditRecord,
    QuarantineRow,
    PersonalDataAlert,
    SecretAlert,
    SourceRecord,
    StewardDecision,
    StewardRequest,
    StateRow,
    Watermark,
)


class SourceClient(Protocol):
    """Read-only access to one source family (HLD 4.3; pilot connectors never write)."""

    def fetch_changes(self, scope: str, cursor: str | None, limit: int) -> ChangePage:
        """Records changed after cursor, oldest first. Raises TransientSourceError on 429 or 5xx."""
        ...


class PublishPort(Protocol):
    """Where connectors hand records. Sync adapter now; a Kafka adapter later (raw.<family>).

    publish() returns only after the batch is durable, so the caller may then move its checkpoint.
    """

    def publish(self, records: Sequence[SourceRecord]) -> PublishAck: ...


class CheckpointStore(Protocol):
    def get_checkpoint(self, tenant_id: str, source_system: str, scope: str) -> str | None: ...

    def put_checkpoint(self, tenant_id: str, source_system: str, scope: str, cursor: str) -> None: ...


class Tx(Protocol):
    """Operations inside one ACID transaction (LLD 3.2). Every call is tenant-scoped."""

    def latest_live_assertion(
        self, tenant_id: str, entity_id: str, attribute: str, source_system: str, source_id: str
    ) -> Assertion | None: ...

    def live_assertions(self, tenant_id: str, entity_id: str, attribute: str) -> list[Assertion]: ...

    def insert_assertion(self, assertion: Assertion) -> None: ...

    def record_entity(self, tenant_id: str, entity_id: str, entity_type: str) -> None:
        """Record the entity's ontology concept (LLD 3.2 `entity`) the first time it commits. The first type stands: an identity
        is never re-typed (a later different type is ignored here; the projector logs it)."""
        ...

    def mark_superseded(self, tenant_id: str, assertion_id: str, superseded_by: str) -> None: ...

    def insert_outbox(self, row: OutboxRow) -> None: ...

    def get_conflict(self, tenant_id: str, entity_id: str, attribute: str) -> Conflict | None: ...

    def save_conflict(self, conflict: Conflict) -> None: ...

    def upsert_current(self, current: CurrentValue) -> None: ...

    def source_assertions(self, tenant_id: str, source_system: str, source_id: str) -> list[Assertion]:
        """Live assertions (tombstones included) written for one source record, across attributes."""
        ...

    def delete_current(self, tenant_id: str, entity_id: str, attribute: str) -> None:
        """Remove the derived current row of an attribute that has no live value left."""
        ...

    def entity_has_current(self, tenant_id: str, entity_id: str) -> bool: ...

    def entity_live_assertions(self, tenant_id: str, entity_id: str) -> list[Assertion]:
        """Every live assertion of one entity across attributes, tombstones left out, ordered by attribute then
        source system, source id (used by the steward merge)."""
        ...

    def insert_quarantine(self, row: QuarantineRow) -> bool:
        """Idempotent by (tenant, source_system, source_id, source_version, reason). False if present."""
        ...


class Lease(Protocol):
    """A named, per-tenant lease held by one process at a time (OI-112: one active relay per tenant). Held until
    `release()`; releasing twice is a no-op. Losing the holder's connection or process frees it."""

    def release(self) -> None: ...


@dataclass(frozen=True, slots=True)
class SourcePermission:
    """The latest permission of one source object as the metadata store holds it (OI-121, S5-36; LLD 4.4). The stored
    row is the truth: graph and vector copies are projections of it, so a rebuild restores this ACL, not the one copied
    when the assertion was written. `acl_refs` and `acl_state` are already decided (fail closed: anything but "known"
    is ("owners-only",)). `as_of` is UTC ISO 8601 with an offset. `projected` is False until every projection took
    this change (a retry pass re-applies the rows still False)."""

    tenant_id: str
    source_system: str
    source_id: str
    acl_refs: tuple[str, ...]
    acl_state: str
    as_of: str
    change_id: str
    projected: bool = False


class MetadataStore(CheckpointStore, Protocol):
    """Metadata store port (PostgreSQL is the default adapter, ADR-03).

    transaction() commits on clean exit and rolls everything back on an exception. The read
    methods below are for projectors, reconciliation and tests; they never mutate.
    """

    def entity_concept(self, tenant_id: str, entity_id: str) -> str | None:
        """The concept recorded for the entity (graph label, LLD 3.3), or None when none is known."""
        ...

    def transaction(self) -> AbstractContextManager[Tx]: ...

    def current(self, tenant_id: str, entity_id: str, attribute: str) -> CurrentValue | None: ...

    def assertions(self, tenant_id: str, entity_id: str, attribute: str) -> list[Assertion]:
        """All assertions including superseded ones, oldest first."""
        ...

    def conflict(self, tenant_id: str, entity_id: str, attribute: str) -> Conflict | None: ...

    def pending_outbox(self, tenant_id: str, limit: int) -> list[OutboxRow]: ...

    def quarantine_rows(self, tenant_id: str) -> list[QuarantineRow]: ...

    def outbox_after(self, tenant_id: str, position: int, limit: int) -> list[OutboxEntry]:
        """Outbox rows of this tenant with position greater than `position`, oldest first.
        Each projector keeps its own position, so one outbox feeds many projectors."""
        ...

    def entity_state(self, tenant_id: str, entity_id: str) -> list[StateRow]:
        """Current winning value of every attribute of the entity, sorted by attribute."""
        ...

    def entity_sources(self, tenant_id: str, entity_id: str) -> list[tuple[str, str]]:
        """(source_system, source_id) of every source record with a live, non-deleted assertion under the entity,
        sorted. Empty for an entity with no facts."""
        ...

    def resolve_quarantine(self, tenant_id: str, quarantine_id: str, resolved_by: str, resolved_at: str) -> bool:
        """Mark a quarantine row released. False if it does not exist or is already resolved."""
        ...

    def live_source_values(
        self, tenant_id: str, source_system: str, attribute: str, source_id_prefix: str
    ) -> dict[str, Any]:
        """source_id -> live value of `attribute` for one source's records whose id starts with the
        prefix. Used by reconciliation to compare the fabric with the source (LLD 4.2)."""
        ...

    def outbox_head(self, tenant_id: str) -> OutboxEntry | None:
        """The newest outbox entry of the tenant: the metadata store's own position (context watermark)."""
        ...

    def get_watermark(self, tenant_id: str, store: str) -> Watermark | None: ...

    def put_watermark(self, tenant_id: str, store: str, position: int, event_time: str) -> None:
        """Positions only move forward; a lower position raises ValueError."""
        ...

    def prune_outbox(self, tenant_id: str, up_to_position: int, created_before: str, limit: int) -> int:
        """Remove at most `limit` outbox rows of this tenant with position <= `up_to_position` AND created strictly
        before `created_before` (UTC ISO 8601), oldest first. Positions of the rows that stay never change. A row whose
        time cannot be read stays. Returns how many rows were removed. The caller decides the bound (OI-112, S5-22)."""
        ...

    def try_lease(self, tenant_id: str, name: str) -> Lease | None:
        """Take the lease `name` for this tenant without waiting; None if another holder has it (OI-112, S5-22)."""
        ...

    # ---- source permissions (OI-121, S5-36) -----------------------------------------------------------------------
    def put_permission(self, permission: SourcePermission) -> bool:
        """Store the permission of one source object if none is held or the held one has a strictly earlier `as_of`
        (monotonic: an older or same-time change never overwrites). True if it was stored."""
        ...

    def get_permission(self, tenant_id: str, source_system: str, source_id: str) -> SourcePermission | None: ...

    def mark_permission_projected(self, tenant_id: str, source_system: str, source_id: str, change_id: str) -> bool:
        """Set `projected` on the held row only if it is still the change `change_id`. False otherwise (a newer change
        arrived meanwhile and keeps its own flag)."""
        ...

    def unprojected_permissions(self, tenant_id: str, limit: int) -> list[SourcePermission]:
        """Held rows whose projections are not all done, oldest `as_of` first (the retry pass)."""
        ...

    def permissions_read_before(self, tenant_id: str, source_system: str, before: str, limit: int) -> list[SourcePermission]:
        """Held rows in state "known" for one source system whose `as_of` is strictly earlier than `before` (UTC ISO
        8601), oldest first: the candidates the stale pass marks stale."""
        ...


class GraphStore(Protocol):
    """Graph projection port (LLD 3.3; Neo4j is the default adapter). A projection is rebuildable
    from the metadata store (ADR-03), so every write is an idempotent upsert. Edges and
    neighbour expansion arrive with the link stage."""

    def upsert_node(self, node: GraphNode) -> None: ...

    def get_node(self, tenant_id: str, entity_id: str) -> GraphNode | None: ...

    def delete_node(self, tenant_id: str, entity_id: str) -> int:
        """Remove the node and its edges. Returns how many nodes were removed (0 if absent): the
        deletion job is idempotent."""
        ...

    def upsert_edge(self, edge: GraphEdge) -> None: ...

    def replace_edges(self, tenant_id: str, carrier_id: str, edges: Sequence[GraphEdge]) -> int:
        """Make `edges` the complete set derived from one carrier entity: edges it produced before
        and no longer produces are dropped, the rest are written. An edge also supported by another
        carrier (or inserted by hand) stays. Returns how many edges were actually removed from the
        graph. Idempotent. An empty list clears the carrier (used when it is deleted)."""
        ...

    def get_visible_node(self, tenant_id: str, entity_id: str, scope: AccessScope) -> GraphNode | None:
        """The node only if the scope may see it. A hidden node and a missing node look the same."""
        ...

    def degree(self, tenant_id: str, entity_id: str, edge_type: str, direction: str) -> int:
        """Edges of one type at a node, unfiltered (a counter, LLD 6.2). Callers never expose it beyond the fan-out cap."""
        ...

    def neighbours(
        self, tenant_id: str, entity_id: str, edge_type: str, direction: str, scope: AccessScope,
        limit: int, after: tuple[float, str] | None = None,
    ) -> EdgePage:
        """Visible edges of one type, heaviest first, one keyset page. `direction` is "out" or "in".
        Access is applied inside the search: hidden targets neither appear nor use up the page, and
        `next_after` is set only if more VISIBLE edges exist."""
        ...

    def update_acl(self, tenant_id: str, source_system: str, source_id: str, acl_refs: Sequence[str], acl_state: str,
                   as_of: str) -> int:
        """Apply a permission change of one source object (OI-121, S5-36) to the nodes built from it, in one tenant.
        Monotonic on `as_of` (an older or same-time change is a no-op); anything but state "known", or no refs, is
        owners-only (HLD 5.4). Returns how many nodes took the change. Same signature as `VectorIndex.update_acl`."""
        ...


class PolicyDecisionPort(Protocol):
    """Policy decision point (C-13; OPA is the default adapter). Fail closed: an error or timeout is
    a denial, decided by the caller (ADR-14)."""

    def decide(self, requester: Requester, purpose: str) -> Decision: ...


class LinkIndex(Protocol):
    """Entity resolution state of the pipeline (LLD 2.1 "resolution candidates"). Every call is
    tenant-scoped. Fake adapter now; a PostgreSQL adapter must pass the same contract suite."""

    def find(self, tenant_id: str, keys: Sequence[tuple[str, str]]) -> set[str]:
        """Entity ids bound to any of the (key_type, key_value) pairs."""
        ...

    def bind(
        self, tenant_id: str, entity_id: str, keys: Sequence[tuple[str, str]], entity_type: str, display_name: str
    ) -> None:
        """Attach keys and a name to an entity. Idempotent. Raises ValueError if a key is already
        bound to a different entity (two entities must be merged by a steward, never silently)."""
        ...

    def candidates(self, tenant_id: str, entity_type: str) -> list[tuple[str, str]]:
        """(entity_id, display_name) of entities of this type, for name similarity."""
        ...

    def decision(self, tenant_id: str, source_system: str, source_id: str) -> PinnedDecision | None: ...

    def record_decision(
        self, tenant_id: str, source_system: str, source_id: str, entity_id: str | None,
        decided_by: str, decided_at: str,
    ) -> None: ...

    def merge(self, tenant_id: str, survivor: str, loser: str) -> int:
        """A steward merged two entities: every key of `loser` now belongs to `survivor`; the survivor keeps its own
        name (it takes the loser's only if it has none); the loser stops being a name candidate; a pinned decision that
        pointed at the loser now points at the survivor. One transaction. Idempotent. Returns how many keys moved."""
        ...


class Signer(Protocol):
    """Tenant signing keys (C-14; Vault and a cloud KMS are the defaults, per-tenant customer-managed
    keys). The key service signs and verifies; the code never holds key material. The signature
    string carries the key id, so a package signed before a rotation still verifies afterwards."""

    def sign(self, tenant_id: str, digest: bytes) -> str: ...

    def verify(self, tenant_id: str, digest: bytes, signature: str) -> bool:
        """False for a wrong tenant, a tampered digest, an unknown key or a revoked key. Never raises."""
        ...


class EvidenceStore(Protocol):
    """Write-once evidence store (HLD 5.1: Object Lock in compliance mode in production)."""

    def put(self, tenant_id: str, object_id: str, content: bytes, retention: str | None = None) -> None:
        """Store once. The same content under the same id again is a no-op; different content raises
        ValueError: evidence is never overwritten. `retention` names a class from
        `core.models.RETENTION_CLASSES` (HLD 15 Table 32); an unknown class raises ValueError, and so
        does a class the store has no period for (fail closed). None means the store's default period."""
        ...

    def get(self, tenant_id: str, object_id: str) -> bytes | None: ...

    def list_ids(self, tenant_id: str, prefix: str = "") -> list[str]:
        """Object ids of this tenant that start with `prefix`, in order. For rebuilds and audits; the tenant's
        objects only. Raises if the store cannot be read: a partial list must never look complete."""
        ...


class RawStaging(Protocol):
    """Short-lived store for raw source bodies before redaction (ADR-29 reference-only bus; OI-87).

    Not write-once and not locked: raw bodies may hold secrets, so nothing here may sit in WORM storage
    for years. Bodies expire after the raw retention (LLD 3.5 `raw`, 30 days). Readable only by the
    acquisition pipeline's role. Every call is tenant-scoped; a key from one tenant never reads another's."""

    def put(self, tenant_id: str, key: str, body: bytes) -> None:
        """Store a body. The same key again replaces it (a re-fetch of the same version)."""
        ...

    def get(self, tenant_id: str, key: str) -> bytes | None:
        """The body, or None if it was never written or has expired."""
        ...

    def delete(self, tenant_id: str, key: str) -> None:
        """Remove a body early (for example after an erasure request). Missing is not an error."""
        ...


class AuditWriter(Protocol):
    """Append-only audit store (C-16; LLD 8.3; ADR-13): "no audit, no action". Every call is tenant-scoped."""

    def append(self, tenant_id: str, kind: str, actor: str, payload: Any, *,
               run_id: str | None = None, subject: str | None = None) -> AuditRecord:
        """Write one record to every location and return it. Raises AuditUnavailable unless every location holds
        it; the caller then takes no action. Payloads hold references and facts, never content or secrets."""
        ...

    def records(self, tenant_id: str, after_seq: int = 0, limit: int = 100) -> list[AuditRecord]:
        """Records after `after_seq`, oldest first (the replay read)."""
        ...

    def verify(self, tenant_id: str) -> AuditCheck:
        """Check the hash chain and that every location holds the same records."""
        ...


class StewardPolicy(Protocol):
    """Decision layer for steward actions (S5-17): may this actor take this action on this subject? Answers allow, deny or
    pending (an approval is under way elsewhere). Adapters: configured rules, an organisation's decision service, a chain
    of layers. A policy that cannot answer must deny; the gate treats a raise as a deny."""

    def decide(self, request: StewardRequest) -> StewardDecision: ...


class OwnerAlerts(Protocol):
    """Tells people about a quarantined secret (to the owner of the source, LLD 4.5 Q-SECRET) or quarantined personal data
    (to data governance, Q-PII). Both are waiting for a human; the alert holds ids and a path, never the value."""

    def secret_found(self, alert: SecretAlert) -> None: ...

    def personal_data_found(self, alert: PersonalDataAlert) -> None: ...


class PackageIndex(Protocol):
    """The package_entity index (LLD 3.2): which sealed packages read which entities, so a change or
    deletion can invalidate them. Every call is tenant-scoped."""

    def record(self, tenant_id: str, package_id: str, entities: Sequence[str], expires_at: str, *,
               versions: Mapping[str, str] | None = None, header: Mapping[str, Any] | None = None) -> None:
        """`versions`: entity id -> the version the package read (LLD 3.2 package_entity). `header`: the package row (seal_hash,
        schema_version, template, ontology_version, class, ttl_seconds, created_at; optional requester, agent_id, purpose,
        evidence_ref). The PostgreSQL adapter needs the header for its foreign key; the memory adapter ignores both."""
        ...

    def packages_for_entity(self, tenant_id: str, entity_id: str) -> list[str]: ...

    def package_refs(self, tenant_id: str, entity_id: str) -> list[Any]:
        """Every package that read the entity, with its expiry and first invalidation (`usep.packages.domain.PackageRef`)."""
        ...

    def invalidate(self, tenant_id: str, package_id: str, reason: str, at: str) -> None: ...

    def invalidation(self, tenant_id: str, package_id: str) -> str | None:
        """The reason a package was invalidated, or None if it is still valid."""
        ...
