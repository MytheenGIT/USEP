"""Shared records. Plain slotted dataclasses: cheap to create, no validation cost on the hot path.

Validation happens once, in the pipeline (LLD 2.1). Field names follow the event envelope in
config/kafka-topics.yaml and the data model in LLD 3.2 (Table 7).

source_version: "source updated time plus sequence" (LLD 3.5). This code uses
YYYY-MM-DDTHH:MM:SS.mmmZ#NNNNNN, which sorts correctly as a string. The exact format is a
proposal [P] until the connector specs fix it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

SOURCE_VERSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z#\d{6}$")

# Quarantine reason codes, LLD 4.5. Q-PII and Q-LINK are added with the classify and link stages.
Q_SCHEMA = "Q-SCHEMA"
Q_SECRET = "Q-SECRET"
Q_VERSION = "Q-VERSION"
Q_SIZE = "Q-SIZE"
Q_PII = "Q-PII"
Q_LINK = "Q-LINK"
Q_UNMAPPED = "Q-UNMAPPED"   # no mapping in the application pack for this source object (gate G1); added 30 Nov 2026 (owner)
Q_STATE = "Q-STATE"         # the project pack has no translation for this source state; the check is not built yet
QUARANTINE_CODES = (Q_SCHEMA, Q_SECRET, Q_PII, Q_LINK, Q_VERSION, Q_SIZE, Q_UNMAPPED, Q_STATE)
# Codes added in quarantine event schema 1.1 (contracts/events/schemas/quarantine/1.1.json). Events with these
# codes carry schema_version "1.1"; the six earlier codes keep "1.0".
NEW_QUARANTINE_CODES = (Q_UNMAPPED, Q_STATE)

# Sensitivity labels in rising order (ontology vocabularies: public 0, internal 1, confidential 2, restricted 3).
SENSITIVITY_LEVELS = ("public", "internal", "confidential", "restricted")

# Evidence retention classes, HLD 15 Table 32. A write names the class; the store maps it to a lock period.
RETAIN_AUDIT = "audit"                        # audit records: 7 years, WORM
RETAIN_COMMIT_PACKAGE = "commit_package"      # commit-class packages: 7 years, WORM
RETAIN_ADVISORY_PACKAGE = "advisory_package"  # advisory packages: 30 days
RETAIN_SNAPSHOT = "snapshot"                  # source snapshots: source life plus 1 year (no fixed period; OI-108)
RETENTION_CLASSES = (RETAIN_AUDIT, RETAIN_COMMIT_PACKAGE, RETAIN_ADVISORY_PACKAGE, RETAIN_SNAPSHOT)

@dataclass(frozen=True, slots=True)
class RawRef:
    """Where a raw source body sits in raw staging (event `raw.<family>` carries this, LLD 3.5, ADR-29)."""

    store: str
    key: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class SecretAlert:
    """Told to the data owner when a record is quarantined as Q-SECRET (LLD 4.5). Never holds the secret:
    only where it was found."""

    tenant_id: str
    source_system: str
    source_id: str
    source_version: str
    path: str                 # where in the record, for example attributes.notes.deploy
    detected_at: str


@dataclass(frozen=True, slots=True)
class PersonalDataAlert:
    """Told to data governance when a record is quarantined as Q-PII (LLD 4.5; HLD 8). The record waits for a human: it is
    excluded unless a DPIA and an ADR exist. Never holds the value: only where it was found."""

    tenant_id: str
    source_system: str
    source_id: str
    source_version: str
    path: str                 # the marked field, for example attributes.profile.home_address
    detected_at: str
    route: str = "data_governance"
    status: str = "review_required"


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """One audit record (LLD 3.2 audit_record). Holds references and facts, never content or secrets. Records
    form a hash chain per tenant: `prev_hash` is the previous record's `hash`."""

    seq: int
    audit_id: str
    tenant_id: str
    kind: str                       # for example commit_intent, commit_result, deletion_certificate
    actor: str
    run_id: str | None
    subject: str | None
    payload: Mapping[str, Any]
    created_at: str
    prev_hash: str
    hash: str


@dataclass(frozen=True, slots=True)
class AuditCheck:
    ok: bool
    records: int
    problems: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StewardActor:
    """Who is asking to take a steward action: the subject, roles and groups from the verified token (CC-33)."""

    subject: str
    roles: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StewardRequest:
    tenant_id: str
    actor: StewardActor
    action: str                       # conflict.acknowledge, conflict.resolve, entity.merge
    subject: str                      # what it is about, for example "<entity_id>/<attribute>"
    detail: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StewardDecision:
    outcome: str                      # allow | deny | pending
    reason: str
    via: str                          # which layer answered
    reference: str | None = None      # an approval or ticket id when pending


# Conflict states, LLD 5.4. A conflict with a chosen winner is recorded but its state is not
# stated in the LLD (open point with ADR-17); WINNER_CHOSEN is a placeholder until it is decided.
CONFLICT_OPEN = "OPEN"
CONFLICT_WINNER_CHOSEN = "WINNER_CHOSEN"
CONFLICT_RESOLVED = "RESOLVED"
CONFLICT_ACKNOWLEDGED = "ACKNOWLEDGED"   # LLD 5.4: an owner accepted the current winner, with a reason


@dataclass(frozen=True, slots=True)
class SourceRecord:
    """A record as a connector extracted it (topic raw.<family>)."""

    tenant_id: str
    source_system: str
    source_id: str
    source_version: str
    content_hash: str
    attributes: Mapping[str, Any]
    acl_ref: str
    classification: str
    extracted_at: str
    size_bytes: int = 0
    # Linking hints from the connector. entity_type keeps linking within one kind of thing;
    # link_keys are strong identifiers (for example ("repository", "owner/name")) shared across
    # sources; display_name enables the name-similarity step when no key matches.
    entity_type: str = ""
    display_name: str = ""
    link_keys: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class EntityEvent:
    """A validated record ready for the fabric writer (topic entity.<domain>)."""

    event_id: str
    tenant_id: str
    entity_id: str
    source_system: str
    source_id: str
    source_version: str
    content_hash: str
    classification: str
    acl_ref: str
    extracted_at: str
    attributes: Mapping[str, Any]
    # Set by the pipeline stages built for C-02 (all optional, so older callers still work):
    entity_type: str = ""                           # the core concept when the mapping gave one, else the connector's type
    mapped_attributes: Mapping[str, Any] | None = None   # ontology attribute name -> value, from the mapping (LLD 3.3)
    ontology_digest: str | None = None              # digest of the pinned core and packs the record was checked against
    evidence_ref: str | None = None                 # the redacted snapshot in the evidence store (`evidence/ref.py`)


@dataclass(slots=True)
class Assertion:
    """entity_assertion row. Append only; only superseded_by is ever set later (LLD 5.1)."""

    assertion_id: str
    tenant_id: str
    entity_id: str
    attribute: str
    source_system: str
    source_id: str
    source_version: str
    value: Any
    acl_ref: str
    created_at: str
    superseded_by: str | None = None
    tombstone: bool = False   # a deletion marker (LLD 5.5); value is None and it never wins
    classification: str = "internal"   # the source record's sensitivity label when it was written


@dataclass(frozen=True, slots=True)
class CurrentValue:
    """entity_current row. Derived; rebuilt from assertions (LLD 5.3)."""

    tenant_id: str
    entity_id: str
    attribute: str
    assertion_id: str | None
    value: Any
    conflict_id: str | None


@dataclass(slots=True)
class Conflict:
    conflict_id: str
    tenant_id: str
    entity_id: str
    attribute: str
    assertion_ids: list[str]
    state: str
    opened_at: str
    updated_at: str
    # Hash of the conflicting values as (source system, source id, value), set while the values disagree and cleared when
    # they converge. An acknowledgement or an owner's closure covers exactly this signature, so a source publishing the
    # same value again changes nothing and a changed value reopens the conflict (LLD 5.4).
    signature: str = ""


@dataclass(frozen=True, slots=True)
class OutboxRow:
    event_id: str
    tenant_id: str
    aggregate_id: str
    attribute: str
    kind: str
    created_at: str


@dataclass(frozen=True, slots=True)
class QuarantineRow:
    """quarantine row. Holds the reason and a reference, never the offending content (LLD 4.5)."""

    quarantine_id: str
    tenant_id: str
    source_system: str
    source_id: str
    source_version: str
    reason: str
    detail: str
    created_at: str
    retry_count: int = 0
    resolved_at: str | None = None   # set when the record was released and landed
    resolved_by: str | None = None


@dataclass(frozen=True, slots=True)
class StateRow:
    """One attribute of an entity as the projectors read it: the winning value and where it came
    from. assertion_id is None when no winner exists (open conflict with no precedence rule)."""

    attribute: str
    value: Any
    assertion_id: str | None
    acl_ref: str | None
    source_system: str | None
    source_id: str | None
    source_version: str | None
    conflict_id: str | None
    classification: str | None = None


@dataclass(frozen=True, slots=True)
class OutboxEntry:
    position: int   # increases with insertion order; a projector's resume point
    row: OutboxRow


@dataclass(frozen=True, slots=True)
class Watermark:
    """Per tenant and store: the last outbox position applied and its event time (LLD 3.2)."""

    position: int
    event_time: str


@dataclass(frozen=True, slots=True)
class GraphNode:
    """Graph projection of one entity (LLD 3.3, slice version).

    acl_refs lists the ACL of every winning assertion. How several ACLs combine on one node is not
    stated in the sources (gap); ABAC in the context engine decides, so none is dropped here.
    Bitemporal history (closing valid_to on change) is not built yet: only the current node.
    """

    tenant_id: str
    entity_id: str
    properties: Mapping[str, Any]
    acl_refs: tuple[str, ...]
    conflicted: tuple[str, ...]
    valid_from: str
    recorded_at: str
    sensitivity: int = 3   # 0 public .. 3 restricted; unknown defaults to the most restrictive (fail closed)


@dataclass(frozen=True, slots=True)
class PinnedDecision:
    """A steward's decision for one source record: link it to entity_id, or None to make it a new
    entity. Applied the next time the record is republished (for example by reconciliation)."""

    entity_id: str | None
    decided_by: str
    decided_at: str


@dataclass(slots=True)
class ChangePage:
    records: list[SourceRecord] = field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


@dataclass(slots=True)
class PublishAck:
    """Result of publishing a batch. A returned ack means the batch is durable."""

    accepted: int = 0
    quarantined: int = 0
    duplicate_or_late: int = 0


@dataclass(frozen=True, slots=True)
class DeletionEvent:
    """A source record is gone. source_version is the version of the source state in which it was
    absent, so a later reappearance in a newer state wins over the tombstone (LLD 5.2 version rule)."""

    tenant_id: str
    source_system: str
    source_id: str
    source_version: str
    extracted_at: str


@dataclass(frozen=True, slots=True)
class StepResult:
    name: str
    status: str            # completed | pending
    removed: int = 0
    completed_at: str | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class DeletionCertificate:
    """Evidence that an entity was removed from every store (LLD 5.5). `complete` is true only when
    every required step ran; otherwise `pending` names what is still outstanding and the entity must
    not be reported as erased."""

    certificate_id: str
    tenant_id: str
    entity_id: str
    requested_at: str
    completed_at: str
    steps: tuple[StepResult, ...]
    complete: bool
    pending: tuple[str, ...]
    deadline_met: bool     # within 24 h of the request (HLD NFR-06)


@dataclass(frozen=True, slots=True)
class GraphEdge:
    """A relationship between two entities of one tenant (LLD 3.3: type, weight 0 to 1, evidence, confidence).
    Edges have no ACL of their own: one is visible only if both endpoints are."""

    tenant_id: str
    from_id: str
    edge_type: str
    to_id: str
    weight: float = 1.0
    source_system: str = ""
    confidence: float = 1.0
    evidence_ref: str | None = None
    carrier_id: str = ""   # the entity whose facts produced this edge ("" for an edge inserted by hand)
    rule: str = ""         # the edge rule that derived it


@dataclass(frozen=True, slots=True)
class EdgePage:
    """A page of edges the requester may see, with the neighbour node on the far side of each.
    `next_after` is a keyset cursor (weight order); None when there are no more."""

    items: tuple[tuple[GraphEdge, GraphNode], ...]
    next_after: tuple[float, str] | None
