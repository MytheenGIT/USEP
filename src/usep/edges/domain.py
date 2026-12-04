"""Edge projector (C-04 projectors, LLD 3.3, 6.2). Derives relationships from entity facts.

Like the graph projector it trusts no event payload: for every entity that changed it reads the
CURRENT state from the metadata store, applies the edge rules, and makes the result the complete
set of edges that entity (the "carrier") produces. Edges the carrier no longer supports disappear
in the same step, and a deleted carrier clears its edges. So the projection can always be rebuilt
by replaying from position zero (ADR-03).

An edge rule is data, not code. It says: an entity of kind K carries facts naming two things by a
shared key; make an edge of type T between the entities those keys resolve to. Example (CODEOWNERS):
the file entity lists owner handles and names its repository; each handle becomes a Team that `owns`
the repository. Rules belong to the organization pack (OI-49); the ones in config are drafts.

Endpoints are resolved through the link index, not the graph: an edge may be written before its
endpoint node is projected (the graph skips an edge whose far node is missing). A key that resolves
to nothing, or to more than one entity, writes no edge and is counted as unresolved. Nothing
re-triggers the carrier when the missing endpoint appears later, so a periodic full replay is the
safety net. This is the known limit of the stateless design.

Validity times (LLD 3.3 Table 8, HLD 5.1 Table 7; OI-102 a, S5-27): an edge is valid from the carrier's current
valid time (the event time of its newest source_version, the same rule as the node), valid_to is open, and
recorded_at is the projection time; the graph store keeps the stored recorded_at when nothing else changed, so a
replay changes nothing. An edge the carrier stops producing is removed, not closed (no edge history yet).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from usep.core.clock import Clock
from usep.core.models import GraphEdge
from usep.graph.model import TemporalEdge, state_valid_from
from usep.core.ports import GraphStore, LinkIndex, MetadataStore

STORE_NAME = "edges"
DEFAULT_BATCH_SIZE = 200  # [P] same as the graph projector
_TOKEN = re.compile(r"^([A-Za-z0-9_]+)(\[\*\])?$")


CARRIER = "@carrier"      # EdgeEnd.key_type: the end is the carrier entity itself (a Change that `modifies` something)
MATCH_EXACT, MATCH_PREFIX = "exact", "prefix"


@dataclass(frozen=True, slots=True)
class TargetRow:
    """One row of a lookup table (application pack `change-targets.yml`) [P]: a value found on the carrier, inside one
    scope (a repository, a Jira project), names the entity bound to (key_type, key_value) in the link index."""
    scope: str
    value: str
    key_type: str
    key_value: str


@dataclass(frozen=True, slots=True)
class EdgeEnd:
    key_type: str   # the link-index key type that names the entity, for example "team_handle"; CARRIER for the carrier itself
    path: str       # where the values sit in the carrier's attributes, for example "rules[*].owners[*]"
    # Optional lookup: with `table`, the values at `path` are not keys themselves. Each is looked up in the rows whose
    # scope equals the carrier's value at `scope_path`, and the matching row names the key. No row, no edge.
    table: tuple[TargetRow, ...] = ()
    scope_path: str = ""
    match: str = MATCH_EXACT   # exact: trimmed and case folded. prefix: case sensitive, the longest prefix wins


@dataclass(frozen=True, slots=True)
class EdgeRule:
    name: str
    carrier_kind: str   # applies to carrier entities whose `kind` attribute equals this
    edge_type: str      # one of the relationship types of the core ontology
    from_end: EdgeEnd
    to_end: EdgeEnd
    weight: float = 1.0
    confidence: float = 1.0
    # Optional condition, same meaning as `when` in a mapping file: every field must hold one of the listed values
    # (case folded). Used where one record kind maps to several concepts, such as a Jira issue.
    when: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def applies_to(self, attributes: Mapping[str, Any]) -> bool:
        if attributes.get("kind") != self.carrier_kind:
            return False
        for field_name, allowed in self.when:
            value = attributes.get(field_name)
            values = value if isinstance(value, (list, tuple)) else [value]
            if not any(isinstance(v, str) and v.strip().casefold() in allowed for v in values):
                return False
        return True


def _fold(text: str) -> str:
    return text.strip().casefold()


def lookup_keys(end: EdgeEnd, attributes: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The link-index keys an end with a lookup table names for this carrier (unique, in order)."""
    scopes = {_fold(s) for s in extract_values(attributes, end.scope_path)}
    rows = [r for r in end.table if _fold(r.scope) in scopes]
    keys: list[tuple[str, str]] = []
    for value in extract_values(attributes, end.path):
        if end.match == MATCH_PREFIX:
            hits = sorted((r for r in rows if value.startswith(r.value)), key=lambda r: len(r.value), reverse=True)
            # two rows with the same longest prefix and different targets: ambiguous, so no edge
            best = [r for r in hits if len(r.value) == len(hits[0].value)] if hits else []
        else:
            best = [r for r in rows if _fold(r.value) == _fold(value)]
        targets = {(r.key_type, r.key_value) for r in best}
        if len(targets) == 1:
            key = next(iter(targets))
            if key not in keys:
                keys.append(key)
    return keys


def rules_from_config(section: Mapping[str, Mapping[str, Any]] | None) -> list[EdgeRule]:
    rules = []
    for name, spec in sorted((section or {}).items()):
        rules.append(
            EdgeRule(
                name=name,
                carrier_kind=spec["carrier_kind"],
                edge_type=spec["edge_type"],
                from_end=EdgeEnd(spec["from"]["key_type"], spec["from"]["path"]),
                to_end=EdgeEnd(spec["to"]["key_type"], spec["to"]["path"]),
                weight=float(spec.get("weight", 1.0)),
                confidence=float(spec.get("confidence", 1.0)),
            )
        )
    return rules


def extract_values(attributes: Mapping[str, Any], path: str) -> list[str]:
    """String values at a small path such as `repository` or `rules[*].owners[*]` (unique, in order)."""
    current: list[Any] = [attributes]
    for token in path.split("."):
        match = _TOKEN.match(token)
        if match is None:
            raise ValueError(f"bad path token {token!r} in {path!r}")
        key, star = match.group(1), match.group(2)
        following: list[Any] = []
        for item in current:
            if isinstance(item, Mapping) and key in item:
                value = item[key]
                if star:
                    if isinstance(value, (list, tuple)):
                        following.extend(value)
                else:
                    following.append(value)
        current = following
    found: list[str] = []
    for item in current:
        for value in (item if isinstance(item, (list, tuple)) else [item]):
            if isinstance(value, str) and value and value not in found:
                found.append(value)
    return found


@dataclass(slots=True)
class EdgeResult:
    rows_read: int = 0
    carriers: int = 0
    edges_written: int = 0
    edges_removed: int = 0
    unresolved: int = 0     # endpoint keys that named no entity, or more than one
    position: int = 0


class EdgeProjector:
    def __init__(
        self,
        store: MetadataStore,
        graph: GraphStore,
        index: LinkIndex,
        rules: Sequence[EdgeRule],
        clock: Clock,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._store, self._graph, self._index = store, graph, index
        self._rules, self._clock, self._batch = list(rules), clock, max(1, batch_size)

    def run_once(self, tenant_id: str) -> EdgeResult:
        result = EdgeResult()
        mark = self._store.get_watermark(tenant_id, STORE_NAME)
        position = result.position = mark.position if mark else 0
        while True:
            entries = self._store.outbox_after(tenant_id, position, self._batch)
            if not entries:
                break
            result.rows_read += len(entries)
            for entity_id in dict.fromkeys(e.row.aggregate_id for e in entries):
                self._project(tenant_id, entity_id, result)
            last = entries[-1]
            self._store.put_watermark(tenant_id, STORE_NAME, last.position, last.row.created_at)
            position = result.position = last.position
        return result

    def _project(self, tenant_id: str, entity_id: str, result: EdgeResult) -> None:
        state = self._store.entity_state(tenant_id, entity_id)
        edges: list[GraphEdge] = []
        if state:  # an entity with no facts left is deleted: its edges are cleared below
            attributes = {s.attribute: s.value for s in state if s.assertion_id is not None}
            source = next((s.source_system for s in state if s.source_system), "")
            times = (state_valid_from(state, self._clock.iso()), self._clock.iso())
            for rule in self._rules:
                if rule.applies_to(attributes):
                    edges.extend(self._derive(tenant_id, entity_id, attributes, source, rule, result, times))
        result.edges_removed += self._graph.replace_edges(tenant_id, entity_id, edges)
        result.edges_written += len(edges)
        result.carriers += 1

    def _derive(self, tenant_id, carrier_id, attributes, source, rule: EdgeRule, result: EdgeResult,
                times: tuple[str, str]) -> list[GraphEdge]:
        starts = self._resolve(tenant_id, carrier_id, rule.from_end, attributes, result)
        ends = self._resolve(tenant_id, carrier_id, rule.to_end, attributes, result)
        seen: set[tuple[str, str]] = set()
        edges = []
        for from_id in starts:
            for to_id in ends:
                if from_id == to_id or (from_id, to_id) in seen:
                    continue
                seen.add((from_id, to_id))
                edges.append(
                    TemporalEdge(tenant_id, from_id, rule.edge_type, to_id, rule.weight, source, rule.confidence,
                                 None, carrier_id, rule.name, valid_from=times[0], valid_to=None, recorded_at=times[1])
                )
        return edges

    def _resolve(self, tenant_id: str, carrier_id: str, end: EdgeEnd, attributes, result: EdgeResult) -> list[str]:
        if end.key_type == CARRIER:
            return [carrier_id]
        keys = lookup_keys(end, attributes) if end.table else [(end.key_type, v) for v in extract_values(attributes, end.path)]
        resolved: list[str] = []
        for key in keys:
            found = self._index.find(tenant_id, [key])
            if len(found) == 1:
                if next(iter(found)) not in resolved:
                    resolved.append(next(iter(found)))
            else:
                result.unresolved += 1  # none, or ambiguous: never guess an endpoint
        return resolved
