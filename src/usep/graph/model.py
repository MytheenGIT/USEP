"""What a graph node and edge hold under LLD 3.3 Table 8, shared by every graph adapter (OI-102, S5-27).

Table 8: a node carries the label `Entity` plus its core concept label (Service, Team, ...), the properties
tenant_id, entity_id, domain, sensitivity, owner_ref, acl_ref, source_system, source_id, source_version, the
bitemporal valid_from, valid_to, recorded_at, and `name` and `summary` for the full-text index. An edge carries
weight, evidence_ref, source_system, confidence and the same three times.

`core.models.GraphNode` and `GraphEdge` predate Table 8, so the extra fields sit on the subclasses `EntityNode`
and `TemporalEdge` here: every caller that takes a GraphNode still works, and an adapter reads the fields with
`getattr` so a plain GraphNode counts as "concept unknown, times open". Folding them into `core.models` is the
recommended next step (record S5-27).

Two rules every adapter applies the same way (the memory adapter is the reference):
- A label is placed in a query as text (labels cannot be parameters), so `check_label` refuses anything that is
  not a plain identifier, a reserved label, or (when the adapter knows them) not an ontology concept id.
- `recorded_at` is when the projection last changed. A write whose content equals what is stored (the signature
  ignores recorded_at) keeps the stored recorded_at, so a replay changes nothing (ADR-03).

Permissions per source (OI-121 graph side, S5-35). A node's `acl_refs` combine the ACLs of several source objects,
so a node also keeps `acl_sources`: one `SourceAcl` (source system, source id, refs, state, as_of) per contributing
source. With acl_sources, `acl_refs` is `effective_acl(acl_sources)`: the union of the refs, or `owners-only` when
any source is unknown or stale or has no refs (HLD 5.4, fail closed). `update_acl` replaces one source's entry only
when its as_of is strictly newer (`apply_acl_change`), and a re-projection keeps a held entry that is newer than the
one it brings (`merge_acl_sources`), so neither an old change nor a replay can undo a revocation.

History (OI-102, S5-35). When the content of a node or edge changes, the stored version is kept as a closed version
(`close_version`, `close_edge`): valid_to is the new version's valid_from (or the old valid_from when the valid time
did not move: a correction) and `superseded_at` the new recorded_at. The current version keeps valid_to open.
`pick_version` answers "as of" on valid time, transaction time, or both. A permission change applies to every
version (permissions are current facts, never history).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from usep.core.models import GraphEdge, GraphNode, StateRow

log = logging.getLogger("usep.graph")

ENTITY_LABEL = "Entity"
RESERVED_LABELS = frozenset({ENTITY_LABEL, "Carrier"})      # the adapter's own labels; never a concept
LABEL_PATTERN = re.compile(r"^[A-Z][A-Za-z0-9]{0,63}$")      # concept ids are UpperCamel (ontology/core/concepts.yml)

# Node fields of Table 8 beyond those GraphNode already has (properties holds every attribute as well).
NODE_EXTRA = ("concept", "domain", "name", "summary", "owner_ref", "source_system", "source_id", "source_version",
              "valid_to")
EDGE_TIMES = ("valid_from", "valid_to", "recorded_at")

OWNERS_ONLY = "owners-only"          # the group only owners hold (HLD 5.4; same value as usep.vector.models)
ACL_KNOWN, ACL_UNKNOWN, ACL_STALE = "known", "unknown", "stale"
ACL_STATES = (ACL_KNOWN, ACL_UNKNOWN, ACL_STALE)
KEY_SEP = "\x1f"


@dataclass(frozen=True, slots=True)
class SourceAcl:
    """The ACL one source object contributes to a node. `as_of`: when the permission was read (UTC ISO 8601,
    normalised), None when unknown."""

    source_system: str
    source_id: str
    acl_refs: tuple[str, ...]
    acl_state: str = "known"
    as_of: str | None = None

    @property
    def key(self) -> str:
        return source_key(self.source_system, self.source_id)

    def to_dict(self) -> dict[str, Any]:
        return {"source_system": self.source_system, "source_id": self.source_id, "acl_refs": list(self.acl_refs),
                "acl_state": self.acl_state, "as_of": self.as_of}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "SourceAcl":
        return cls(d.get("source_system") or "", d.get("source_id") or "", tuple(d.get("acl_refs") or ()),
                   d.get("acl_state") or ACL_UNKNOWN, d.get("as_of"))


@dataclass(frozen=True, slots=True)
class EntityNode(GraphNode):
    """A GraphNode with the rest of Table 8. `concept` is the core concept label (None: unknown, only `Entity`)."""

    concept: str | None = None
    domain: str | None = None
    name: str | None = None
    summary: str | None = None
    owner_ref: str | None = None
    source_system: str | None = None
    source_id: str | None = None
    source_version: str | None = None
    valid_to: str | None = None          # None: open interval (the current version)
    acl_sources: tuple[SourceAcl, ...] = ()   # ACL per source object (OI-121); () for a node written without it
    superseded_at: str | None = None     # when a closed version was replaced (transaction time); None when current


@dataclass(frozen=True, slots=True)
class TemporalEdge(GraphEdge):
    """A GraphEdge with its validity times (HLD 5.1 Table 7, LLD 3.3 Table 8; OI-102 a)."""

    valid_from: str | None = None
    valid_to: str | None = None
    recorded_at: str | None = None
    superseded_at: str | None = None     # set on a closed version only (history, OI-102)


class LabelRefused(ValueError):
    """A concept label that must not reach a query."""


def check_label(label: str, allowed: Iterable[str] | None = None) -> str:
    if not isinstance(label, str) or not LABEL_PATTERN.match(label):
        raise LabelRefused(f"label {label!r} must match {LABEL_PATTERN.pattern}")
    if label in RESERVED_LABELS:
        raise LabelRefused(f"label {label!r} is reserved")
    if allowed is not None and label not in set(allowed):
        raise LabelRefused(f"label {label!r} is not an ontology concept")
    return label


def concept_of(node: GraphNode) -> str | None:
    return getattr(node, "concept", None)


def labels_of(node: GraphNode) -> tuple[str, ...]:
    concept = concept_of(node)
    return (ENTITY_LABEL, concept) if concept else (ENTITY_LABEL,)


def as_entity_node(node: GraphNode, **changes: Any) -> EntityNode:
    """The node as an EntityNode (a plain GraphNode gets empty Table 8 extras), with `changes` applied."""
    base = {f.name: getattr(node, f.name, None) for f in dataclasses.fields(EntityNode)}
    base.update(changes)
    return EntityNode(**base)


def as_temporal_edge(edge: GraphEdge, **changes: Any) -> TemporalEdge:
    base = {f.name: getattr(edge, f.name, None) for f in dataclasses.fields(TemporalEdge)}
    base.update(changes)
    return TemporalEdge(**base)


def table8(node: GraphNode) -> dict[str, Any]:
    """Every Table 8 field of a node, plus the labels, as plain values (used by the rebuild comparison)."""
    return {
        "labels": list(labels_of(node)), "tenant_id": node.tenant_id, "entity_id": node.entity_id,
        "properties": dict(node.properties), "acl_refs": list(node.acl_refs), "conflicted": list(node.conflicted),
        "sensitivity": node.sensitivity, "valid_from": node.valid_from, "recorded_at": node.recorded_at,
        **{k: getattr(node, k, None) for k in NODE_EXTRA},
        "acl_sources": [a.to_dict() for a in sorted(acl_sources_of(node), key=lambda a: a.key)],
    }


def edge_fields(edge: GraphEdge) -> dict[str, Any]:
    return {
        "tenant_id": edge.tenant_id, "from_id": edge.from_id, "edge_type": edge.edge_type, "to_id": edge.to_id,
        "weight": float(edge.weight), "source_system": edge.source_system, "confidence": float(edge.confidence),
        "evidence_ref": edge.evidence_ref, "carrier_id": edge.carrier_id, "rule": edge.rule,
        **{k: getattr(edge, k, None) for k in EDGE_TIMES},
    }


def _digest(fields: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()


def node_signature(node: GraphNode) -> str:
    """Hash of everything but recorded_at: equal signatures mean the write changes nothing."""
    fields = table8(node)
    fields.pop("recorded_at")
    return _digest(fields)


def edge_signature(edge: GraphEdge) -> str:
    """Hash of everything but recorded_at."""
    fields = edge_fields(edge)
    fields.pop("recorded_at")
    return _digest(fields)


def state_valid_from(state: Iterable[StateRow], default: str) -> str:
    """The valid time of an entity's current state: the event time of its newest source_version (the part before
    '#', LLD 3.5 "source updated time plus sequence"), else `default`."""
    versions = [s.source_version for s in state if s.source_version]
    return max(versions).split("#", 1)[0] if versions else default


def newest_source(state: Iterable[StateRow]) -> StateRow | None:
    """The winning row with the newest source_version: the source a node names in Table 8's source_* fields."""
    rows = [s for s in state if s.assertion_id is not None and s.source_version]
    return max(rows, key=lambda s: (s.source_version, s.attribute)) if rows else None


@dataclass(frozen=True, slots=True)
class GraphExport:
    """One tenant's whole projection: nodes by entity_id (`table8` fields), edges by (from_id, edge_type, to_id)."""

    tenant_id: str
    nodes: Mapping[str, Mapping[str, Any]]
    edges: Mapping[tuple[str, str, str], Mapping[str, Any]]


def settle_node(existing: GraphNode, node: GraphNode, counter=None) -> GraphNode:
    """The node to store over `existing` (shared rule for every adapter). Re-typing is refused: a stored concept
    wins over a different one (logged, counted on `counter.retype_refused`), and a node that names no concept keeps
    the stored one. A held per-source ACL newer than the incoming one is kept (`merge_acl_sources`), so a
    re-projection cannot undo a revocation. Equal content keeps the stored recorded_at."""
    if acl_sources_of(node) and acl_sources_of(existing):
        node = with_acl_sources(node, merge_acl_sources(acl_sources_of(existing), acl_sources_of(node)))
    old, new = concept_of(existing), concept_of(node)
    if old is not None and new != old:
        if new is not None:
            log.warning("graph: refused to re-type %s/%s from %s to %s", node.tenant_id, node.entity_id, old, new)
            if counter is not None:
                counter.retype_refused += 1
        node = as_entity_node(node, concept=old, domain=getattr(existing, "domain", None))
    if node_signature(existing) == node_signature(node):
        return existing
    return node


# ---- permissions per source (OI-121, S5-35) ----------------------------------------------------------------------

def source_key(source_system: str, source_id: str) -> str:
    return f"{source_system}{KEY_SEP}{source_id}"


def acl_sources_of(node: GraphNode) -> tuple[SourceAcl, ...]:
    return tuple(getattr(node, "acl_sources", None) or ())


def parse_as_of(value: str) -> datetime:
    """An ISO 8601 time with a UTC offset as an aware UTC datetime; anything else: ValueError (it cannot be
    ordered against another source's time)."""
    if not isinstance(value, str) or not value:
        raise ValueError("as_of is required")
    try:
        when = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        raise ValueError(f"as_of {value!r} is not ISO 8601") from None
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError(f"as_of {value!r} has no UTC offset")
    return when.astimezone(timezone.utc)


def normalise_as_of(value: str) -> str:
    """One spelling per instant: UTC, milliseconds, `Z` (LLD 1 convention)."""
    when = parse_as_of(value)
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


def _later(a: str | None, b: str | None) -> bool:
    """True when `a` is strictly later than `b`; a missing time is earlier than any time."""
    if a is None:
        return False
    if b is None:
        return True
    return parse_as_of(a) > parse_as_of(b)


def effective_acl(sources: Sequence[SourceAcl]) -> tuple[str, ...]:
    """The node's acl_refs: owners-only when any source is not known or names no refs (HLD 5.4); otherwise the
    sorted union (the access rule then needs every ref, `core.access.node_visible`)."""
    if not sources:
        return (OWNERS_ONLY,)
    refs: set[str] = set()
    for src in sources:
        if src.acl_state != ACL_KNOWN or not src.acl_refs:
            return (OWNERS_ONLY,)
        refs.update(src.acl_refs)
    return tuple(sorted(refs))


def with_acl_sources(node: GraphNode, sources: Iterable[SourceAcl]) -> EntityNode:
    ordered = tuple(sorted(sources, key=lambda a: a.key))
    return as_entity_node(node, acl_sources=ordered, acl_refs=effective_acl(ordered))


def merge_acl_sources(stored: Sequence[SourceAcl], incoming: Sequence[SourceAcl]) -> tuple[SourceAcl, ...]:
    """Incoming sources win, except where the stored entry for the same source is strictly newer (a permission
    sync after the assertion). A stored source the incoming node no longer has is dropped: it no longer
    contributes."""
    held = {a.key: a for a in stored}
    out = []
    for src in incoming:
        old = held.get(src.key)
        out.append(old if old is not None and _later(old.as_of, src.as_of) else src)
    return tuple(sorted(out, key=lambda a: a.key))


def acl_sources_from_state(state: Iterable[StateRow]) -> tuple[SourceAcl, ...]:
    """One SourceAcl per source object among the entity's rows. as_of is the event time of the newest
    source_version of that source (the ACL was read with the content), None when it cannot be read. A source
    with no ACL ref is `unknown` (owners-only)."""
    groups: dict[tuple[str, str], tuple[set[str], list[str]]] = {}
    for s in state:
        if not (s.acl_ref or s.source_system or s.source_id):
            continue
        refs, versions = groups.setdefault((s.source_system or "", s.source_id or ""), (set(), []))
        if s.acl_ref:
            refs.add(s.acl_ref)
        if s.source_version:
            versions.append(s.source_version.split("#", 1)[0])
    out = []
    for (system, sid), (refs, versions) in sorted(groups.items()):
        as_of = None
        for v in versions:
            try:
                t = normalise_as_of(v)
            except ValueError:
                continue
            as_of = t if as_of is None or _later(t, as_of) else as_of
        out.append(SourceAcl(system, sid, tuple(sorted(refs)), ACL_KNOWN if refs else ACL_UNKNOWN, as_of))
    return tuple(out)


def check_acl_update(tenant_id: str, source_system: str, source_id: str, acl_refs: Sequence[str], acl_state: str,
                     as_of: str) -> SourceAcl:
    """Validates a permission change for `update_acl` and returns the entry to hold. Refused (ValueError): no
    tenant or source, a state not in ACL_STATES, an as_of without offset. A known state with no refs is held as
    unknown (no ACL means unknown, HLD 5.4)."""
    if not tenant_id or not source_system or not source_id:
        raise ValueError("a permission change must name its tenant, source system and source id")
    if acl_state not in ACL_STATES:
        raise ValueError(f"acl_state must be one of {ACL_STATES}")
    if isinstance(acl_refs, str):
        raise ValueError("acl_refs must be a sequence of refs, not one string")
    refs = tuple(sorted({r for r in acl_refs if r}))
    state = acl_state if refs else ACL_UNKNOWN
    return SourceAcl(source_system, source_id, refs if state == ACL_KNOWN else (), state, normalise_as_of(as_of))


def holds_source(node: GraphNode, change: SourceAcl) -> bool:
    """The node takes this source's permission: it lists the source in acl_sources, or (a node written without
    acl_sources) the source is its Table 8 source."""
    sources = acl_sources_of(node)
    if sources:
        return any(a.key == change.key for a in sources)
    return (getattr(node, "source_system", None), getattr(node, "source_id", None)) == (change.source_system,
                                                                                     change.source_id)


def apply_acl_change(node: GraphNode, change: SourceAcl) -> EntityNode | None:
    """The node with `change` applied, or None when the node does not hold that source or its entry is as new or
    newer (strictly newer applies; equal time is a replay). A node written without acl_sources keeps its old
    refs as a separate entry with no time (more refs only ever narrow access, so nothing opens)."""
    if not holds_source(node, change):
        return None
    sources = list(acl_sources_of(node))
    if not sources:
        legacy = tuple(r for r in node.acl_refs if r != OWNERS_ONLY)
        sources = [SourceAcl("", "", legacy, ACL_KNOWN if legacy else ACL_UNKNOWN, None)]
    for i, src in enumerate(sources):
        if src.key == change.key:
            if not _later(change.as_of, src.as_of):
                return None
            sources[i] = change
            break
    else:
        sources.append(change)
    return with_acl_sources(node, sources)


# ---- history (OI-102, S5-35) --------------------------------------------------------------------------------------

def closing_time(old_valid_from: str | None, new_valid_from: str | None, fallback: str) -> str:
    """valid_to for the version being replaced: the new valid_from when the valid time moved forward, else the old
    valid_from (a correction: the old version held for no valid time), else `fallback`."""
    if new_valid_from and (old_valid_from is None or new_valid_from > old_valid_from):
        return new_valid_from
    return old_valid_from or new_valid_from or fallback


def close_version(old: GraphNode, new: GraphNode | None, now: str) -> EntityNode:
    """`old` as a closed version, replaced by `new` (None: retired at `now`)."""
    if new is None:
        return as_entity_node(old, valid_to=closing_time(old.valid_from, now, now), superseded_at=now)
    return as_entity_node(old, valid_to=closing_time(old.valid_from, new.valid_from, now),
                          superseded_at=new.recorded_at or now)


def close_edge(old: GraphEdge, new: GraphEdge | None, now: str) -> TemporalEdge:
    old_from = getattr(old, "valid_from", None)
    if new is None:
        return as_temporal_edge(old, valid_to=closing_time(old_from, now, now), superseded_at=now)
    return as_temporal_edge(old, valid_to=closing_time(old_from, getattr(new, "valid_from", None), now),
                            superseded_at=getattr(new, "recorded_at", None) or now)


def in_version(version: Any, valid_at: str | None, known_at: str | None) -> bool:
    """True when the version held at valid time `valid_at` and was the graph's record at transaction time
    `known_at` (either may be None: not constrained). Times are UTC ISO 8601 strings of one format (LLD 1)."""
    if valid_at is not None:
        start, end = getattr(version, "valid_from", None), getattr(version, "valid_to", None)
        if start is None or start > valid_at or (end is not None and valid_at >= end):
            return False
    if known_at is not None:
        start, end = getattr(version, "recorded_at", None), getattr(version, "superseded_at", None)
        if start is None or start > known_at or (end is not None and known_at >= end):
            return False
    return True


def pick_version(versions: Sequence[Any], valid_at: str | None, known_at: str | None) -> Any | None:
    """Among versions (oldest first, the current one last), the latest that matches."""
    found = [v for v in versions if in_version(v, valid_at, known_at)]
    return found[-1] if found else None
