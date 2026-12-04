"""Gate G1: check a source record against the pinned ontology (LLD 2.1, 4.5; HLD 6 Table 9 constraints).

The gate answers three questions about one record, in order:
1. What is it? The application pack's mapping for the record's source system turns the source
   object (`attributes["kind"]`, else `entity_type`) into a core concept.
2. Is that allowed? A source object with no mapping follows the mapping file's `on_unmapped`
   policy: `quarantine` (the record is rejected with Q-SCHEMA and the words "unmapped type") or
   `evidence` (it passes and can still support other entities).
3. Is it well formed? For a mapped concept, every required attribute is present and every
   enumerated attribute holds an allowed value.

Statuses that pass: mapped, relationship, carrier, unmodelled, evidence. A record that fails is
quarantined by the pipeline; nothing is guessed and nothing is dropped.

This validator reads the YAML definitions. The Turtle shapes in ontology/shapes/ are checked by pack
CI with rdflib. Both come from the same core, and a test keeps them in step on the cases that matter,
so rdflib stays out of the run-time path.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Mapping

from usep.core.models import Q_STATE, Q_UNMAPPED, SourceRecord
from usep.ontology.bundle import AttributeDef, MappingEntry, OntologyBundle, _DATE_RE

MAPPED, RELATIONSHIP, CARRIER, UNMODELLED, EVIDENCE, REJECTED = (
    "mapped", "relationship", "carrier", "unmodelled", "evidence", "rejected",
)


def resolve_field(attributes: Mapping[str, Any], path: str) -> Any:
    """The value a mapping's source field names (see ontology/MAPPING-FORMAT.md, "Field paths").
    Order: the whole path as one key (connectors flatten like "issue.summary"); then the path walked through
    nested mappings; then the last segment alone, which is what the gate did before nested paths were read."""
    if path in attributes:
        return attributes[path]
    current: Any = attributes
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            current = None
            break
        current = current[part]
    if current is not None:
        return current
    return attributes.get(path.rsplit(".", 1)[-1])


def _when_matches(value: Any, allowed: tuple[str, ...]) -> bool:
    """A mapping condition (ontology/MAPPING-FORMAT.md, "Conditions"; architect decision 1 Dec 2026, OI-131):
    an empty list means the field has no value (for example a page with no label); a list value (several labels) matches
    when any of its values is allowed; a single value matches when it is allowed. Matching is exact, as before."""
    values = [v for v in value if v not in (None, "")] if isinstance(value, (list, tuple, set, frozenset)) \
        else ([] if value in (None, "") else [value])
    if not allowed:
        return not values
    return any(str(v) in allowed for v in values)


@dataclass(frozen=True, slots=True)
class GateOutcome:
    status: str
    concept: str | None = None
    detail: str = ""
    code: str = ""              # quarantine reason when rejected (Q-UNMAPPED for an unmapped type); "" means Q-SCHEMA

    @property
    def ok(self) -> bool:
        return self.status != REJECTED


class OntologyGate:
    def __init__(self, bundle: OntologyBundle) -> None:
        self.bundle = bundle
        self.stats: Counter[str] = Counter()   # how many records took each path; for the metrics later

    def check(self, record: SourceRecord) -> GateOutcome:
        outcome = self._check(record)
        self.stats[outcome.status] += 1
        return outcome

    @property
    def digest(self) -> str:
        """Digest of the pinned core and packs this gate checks against (recorded on the event)."""
        return self.bundle.pins.digest

    def mapped_attributes(self, record: SourceRecord, outcome: GateOutcome) -> dict[str, Any] | None:
        """Ontology attribute name -> value for a record the gate mapped to a concept (LLD 3.3 names), or None.
        Only fields the mapping names are read; an empty value is left out."""
        if outcome.status != MAPPED:
            return None
        attributes = record.attributes
        kind = str(attributes.get("kind") or record.entity_type or "")
        system = self.bundle.mappings.get(record.source_system)
        entry = self._find(system.entries, kind, attributes) if system else None
        if entry is None:
            return None
        out: dict[str, Any] = {}
        for onto_attr, source in entry.fields.items():
            value = resolve_field(attributes, source.split("(", 1)[0].strip())
            if value is not None and value != "" and value != []:
                if "(" in source:                    # a state the project pack translates (HLD 6 Table 10)
                    value = self.bundle.translate(record.source_system, onto_attr, value, entry.entity,
                                                 attributes.get("status_category"))
                    if value is None:
                        continue                  # the gate refused such a record (Q-STATE); never a guess
                out[onto_attr] = value
        return out

    # ---- steps ------------------------------------------------------------------------------------
    def _check(self, record: SourceRecord) -> GateOutcome:
        attributes = record.attributes
        kind = str(attributes.get("kind") or record.entity_type or "")
        system = self.bundle.mappings.get(record.source_system)
        if system is None:
            return GateOutcome(REJECTED, detail=f"unmapped type: no mapping for source system {record.source_system}",
                               code=Q_UNMAPPED)
        entry = self._find(system.entries, kind, attributes)
        if entry is None:
            if system.on_unmapped == "evidence":
                return GateOutcome(EVIDENCE)
            # name the field that tells types apart (not its value), so the owner knows where to look
            keys = sorted({k for e in system.entries if e.source_object == kind for k in e.when})
            hint = f" ({', '.join(keys)})" if keys else ""
            return GateOutcome(REJECTED, detail=f"unmapped type: {record.source_system}/{kind or '(no kind)'}{hint}",
                               code=Q_UNMAPPED)
        if entry.relationship:
            return GateOutcome(RELATIONSHIP)
        if entry.entity is None:
            return GateOutcome(entry.role if entry.role in (CARRIER, UNMODELLED, EVIDENCE) else EVIDENCE)
        problem, code = self._validate(entry, attributes, record.source_system)
        if problem:
            return GateOutcome(REJECTED, entry.entity, problem, code)
        return GateOutcome(MAPPED, entry.entity)

    @staticmethod
    def _find(entries: list[MappingEntry], kind: str, attributes: Mapping[str, Any]) -> MappingEntry | None:
        for e in entries:   # most specific pack level first
            if e.source_object != kind:
                continue
            if all(_when_matches(attributes.get(k), allowed) for k, allowed in e.when.items()):
                return e
        return None

    def _validate(self, entry: MappingEntry, attributes: Mapping[str, Any], source_system: str = "") -> tuple[str, str]:
        """(problem, quarantine code). An empty problem means the record passes; an empty code means Q-SCHEMA."""
        concept = self.bundle.concepts[entry.entity or ""]
        mapped: dict[str, tuple[Any, bool]] = {}   # ontology attribute -> (value, translated by another pack)
        for onto_attr, source in entry.fields.items():
            translated = "(" in source               # "issue.status (project pack maps this)": value is not checked here
            key = source.split("(", 1)[0].strip()
            value = resolve_field(attributes, key)
            mapped[onto_attr] = (value, translated)
        for name, attr in concept.attributes.items():
            value, translated = mapped.get(name, (None, False))   # only mapped fields count: a source field that
            # happens to share an ontology attribute name does not mean the same thing
            if value is None or value == "" or value == []:
                if attr.required:
                    return f"missing required attribute: {name}", ""
                continue
            if translated:
                core = self.bundle.translate(source_system, name, value, entry.entity, attributes.get("status_category"))
                if core is None:       # no rule for this state: quarantine it, never guess (HLD 6 Table 10; Q-STATE)
                    return f"no state rule for {name} (project pack): the source state has no core value", Q_STATE
                problem = self._check_value(attr, core)
                if problem:            # the table gives a value this concept does not allow
                    return f"the state rule for {name} gives a value this concept does not allow", Q_STATE
                continue
            problem = self._check_value(attr, value)
            if problem:
                return problem, ""
        return "", ""

    def _check_value(self, attr: AttributeDef, value: Any) -> str:
        items = value if attr.multi and isinstance(value, (list, tuple)) else [value]
        allowed = self.bundle.vocabularies.get(attr.values_ref) if attr.values_ref else None
        for item in items:
            if attr.type == "enum":
                if allowed is not None and str(item).strip().lower() not in allowed:
                    return f"value not allowed for {attr.name}"
            elif attr.type == "date":
                if not isinstance(item, str) or not _DATE_RE.match(item):
                    return f"{attr.name} must be a date (YYYY-MM-DD)"
            elif attr.type == "string":
                if not isinstance(item, str):
                    return f"{attr.name} must be text"
        return ""
