"""Load the core and the pinned packs from disk (HLD 6.1: a tenant pins exact pack versions).

What is checked here, at load time, and fails closed with ConfigError:
- every pinned pack exists, has a valid manifest and needs a core version that is loaded;
- a pack marked reference_only is refused unless the config allows it (it shows shape, not content);
- with `require_signed` (ontology.require_signed) only a checkout verified by the registry client is accepted
  (C-06, C-07; `usep.registry`): every file read is re-hashed against the signed release manifests, and the core and
  pack versions must be the verified ones. A plain Git folder is refused, whatever its `signed` flag says;
- two pinned packs at one level may not define the same concept (CC-16);
- a mapping must name a known concept, and its fields must be attributes of that concept;
- a registered system's `source_refs` name one of its own source systems, and two systems at one level may not claim
  the same reference (CC-16); a more specific level wins. An organization pack's `system-scopes.yml` may add a
  regulatory scope to a registered system and never remove one (OI-63, decision of 1 Dec 2026; S5-40).

What is NOT checked here: that a pack only adds and only tightens. That is pack CI
(ontology/tools/check_ontology.py). The loader trusts a pack that passed CI.

The digest covers the bytes of every file that defines the pinned ontology, so any edit changes it.
Line endings are normalised first so a Windows checkout and a Linux checkout agree.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from usep.core.config import Config
from usep.core.errors import ConfigError

LEVEL_ORDER = ("industry", "organization", "application", "project")   # least to most specific (HLD 6.1)
_FOLDER_FOR_LEVEL = {"industry": "industry", "organization": "org", "application": "app", "project": "project"}
_CARRIER_ROLES = frozenset({"carrier", "unmodelled", "evidence"})
_POLICY_EFFECTS = frozenset({"deny", "require_approval", "restrict_to_owners"})   # nothing that grants access


def _approval_problem(pack_approvals: Mapping[str, Any], base: Mapping[str, Any]) -> str | None:
    """Why `pack_approvals` is looser than `base`, or None (same rule as pack CI, `ontology/tools/check_ontology.py`)."""
    if pack_approvals.get("autonomous") is True:
        return "approvals.autonomous must not be true"
    for key in ("approvers", "min_tier"):
        if key in pack_approvals:
            v, floor = pack_approvals[key], base.get(key, 0)
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                return f"approvals.{key} must be a whole number of 0 or more"
            if isinstance(floor, int) and v < floor:
                return f"approvals.{key} {v} is lower than {floor} already required"
    if base.get("change_board_record") is True and pack_approvals.get("change_board_record") is False:
        return "approvals.change_board_record cannot be switched off"
    return None
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ---- regulatory scope by source reference (OI-63; S5-40) -------------------------------------------------
REGULATORY_SCOPE = "regulatory_scope"          # the core policy hook (ontology/core/policy-hooks.yml; HLD 6 Table 9)
# Which record attribute carries the source reference a `systems.yml` row names, per connector: the Git connector sets
# `repository` (owner/name) on repository and file records, Jira sets `project` (the project key) on issues and issue
# links, Confluence sets `space` (the space key) on pages. Team and package records carry none of them, on purpose:
# they are shared across repositories, so they get no scope. A source not listed here never matches (never a guess).
SOURCE_REF_ATTRIBUTE: Mapping[str, str] = {"git": "repository", "jira": "project", "confluence": "space"}
SOURCE_REF_KEYS = frozenset({"source_system", "ref", "note"})
SYSTEM_SCOPE_FILE = "system-scopes.yml"
SYSTEM_SCOPE_KEYS = frozenset({"system_id", "add", "note"})


def ref_key(ref: Any) -> str:
    """How two references compare: trimmed and case folded (GitHub repository names and Jira and Confluence keys do not
    depend on case, so `Acme/Shop` and `acme/shop` are one reference and collide at load)."""
    return str(ref).strip().casefold()


def source_ref_of(record: Any) -> str | None:
    """The record's source reference (repository, project key or space key), or None when its connector has none."""
    attribute = SOURCE_REF_ATTRIBUTE.get(str(getattr(record, "source_system", "")))
    value = (getattr(record, "attributes", None) or {}).get(attribute) if attribute else None
    return value.strip() if isinstance(value, str) and value.strip() else None


# ---- versions -----------------------------------------------------------------------------------
def _parse_version(text: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text.strip())
    if not match:
        raise ConfigError(f"not a semantic version: {text!r}")
    return int(match[1]), int(match[2]), int(match[3])


def satisfies(version: str, spec: str) -> bool:
    """True if `version` meets every comparator in `spec`, for example ">=0.1.0 <1.0.0"."""
    have = _parse_version(version)
    for part in spec.split():
        match = re.fullmatch(r"(>=|<=|==|>|<)(\d+\.\d+\.\d+)", part)
        if not match:
            raise ConfigError(f"unsupported version range: {spec!r}")
        want = _parse_version(match[2])
        op = match[1]
        ok = {">=": have >= want, "<=": have <= want, "==": have == want, ">": have > want, "<": have < want}[op]
        if not ok:
            return False
    return True


# ---- value objects -------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PackPin:
    id: str
    level: str
    version: str


@dataclass(frozen=True, slots=True)
class OntologyPins:
    """What a package records: the core version, each pinned pack, and a digest of every file."""

    core_version: str
    packs: tuple[PackPin, ...]
    digest: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "core": self.core_version,
            "packs": [{"id": p.id, "level": p.level, "version": p.version} for p in self.packs],
            "digest": self.digest,
        }


@dataclass(frozen=True, slots=True)
class AttributeDef:
    name: str
    type: str = "string"
    required: bool = False
    multi: bool = False
    values_ref: str | None = None


@dataclass(frozen=True, slots=True)
class ConceptDef:
    id: str
    parent: str | None
    attributes: Mapping[str, AttributeDef]   # includes the parent's, so a subclass inherits them


@dataclass(frozen=True, slots=True)
class MappingEntry:
    source_object: str
    when: Mapping[str, tuple[str, ...]]
    entity: str | None
    relationship: str | None
    role: str | None
    fields: Mapping[str, str]
    pack_level: str


@dataclass(frozen=True, slots=True)
class SystemDef:
    """A system an application pack registers and maps to a core type (HLD 6 Table 10)."""

    system_id: str
    core_type: str
    source_systems: tuple[str, ...]
    regulatory_scope: tuple[str, ...]
    status: str
    source_refs: tuple[tuple[str, str], ...] = ()   # (source system, reference) this system won at load (OI-63) [P]


@dataclass(slots=True)
class SourceMapping:
    source_system: str
    on_unmapped: str = "quarantine"          # quarantine | evidence
    entries: list[MappingEntry] = field(default_factory=list)   # most specific level first


# ---- mapping file format ----------------------------------------------------------------------------
# One YAML file per source system, in `<pack>/mappings/`. The format is written down in
# ontology/MAPPING-FORMAT.md; this is the check that enforces it. A mapping file that breaks it fails the
# load (fail closed): a typo in a key must not silently turn a rule off.
MAPPING_FILE_KEYS = frozenset({"source_system", "on_unmapped", "mappings", "unmapped_policy", "permissions"})
MAPPING_ENTRY_KEYS = frozenset(
    {"source_object", "when", "entity", "fields", "role", "relationship", "from_entity", "to_entity", "note"}
)


def validate_mapping_file(name: str, data: Any, concepts: Mapping[str, Any], relationships: frozenset[str] | set[str]) -> None:
    """Raise ConfigError for the first way a mapping file breaks the format."""
    if not isinstance(data, Mapping):
        raise ConfigError(f"{name}: a mapping file must be a YAML mapping")
    unknown = sorted(set(data) - MAPPING_FILE_KEYS)
    if unknown:
        raise ConfigError(f"{name}: unknown top-level key {unknown[0]!r}")
    if not isinstance(data.get("mappings", []), list):
        raise ConfigError(f"{name}: mappings must be a list")
    seen: set[tuple[str, tuple[tuple[str, tuple[str, ...]], ...]]] = set()
    for index, m in enumerate(data.get("mappings", [])):
        where = f"{name}: mappings[{index}]"
        if not isinstance(m, Mapping):
            raise ConfigError(f"{where} must be a mapping")
        bad = sorted(set(m) - MAPPING_ENTRY_KEYS)
        if bad:
            raise ConfigError(f"{where}: unknown key {bad[0]!r}")
        source_object = m.get("source_object")
        if not isinstance(source_object, str) or not source_object:
            raise ConfigError(f"{where}: source_object is required")
        kinds = [k for k in ("entity", "relationship", "role") if m.get(k) is not None]
        # `entity: null` with no role is allowed: the object makes no entity and serves as evidence (the gate's default).
        if len(kinds) > 1 or (not kinds and "entity" not in m):
            raise ConfigError(f"{where} ({source_object}): give exactly one of entity, relationship or role")
        if m.get("fields") is not None and "entity" not in kinds:
            raise ConfigError(f"{where} ({source_object}): fields only belong to an entity mapping")
        if m.get("fields") is not None and not isinstance(m["fields"], Mapping):
            raise ConfigError(f"{where} ({source_object}): fields must be a mapping")
        if "relationship" in kinds:
            if m["relationship"] not in relationships:
                raise ConfigError(f"{where} ({source_object}): unknown relationship {m['relationship']}")
            for end in ("from_entity", "to_entity"):
                if m.get(end) is not None and m[end] not in concepts:
                    raise ConfigError(f"{where} ({source_object}): {end} is an unknown concept {m[end]}")
            if m.get("from_entity") is None:
                raise ConfigError(f"{where} ({source_object}): a relationship mapping needs from_entity")
        elif m.get("from_entity") is not None or m.get("to_entity") is not None:
            raise ConfigError(f"{where} ({source_object}): from_entity and to_entity only belong to a relationship")
        when = m.get("when") or {}
        if not isinstance(when, Mapping) or any(not isinstance(v, (list, tuple, type(None))) for v in when.values()):
            raise ConfigError(f"{where} ({source_object}): when must map each field to a list of values")
        key = (source_object, tuple(sorted((str(k), tuple(str(x) for x in (v or []))) for k, v in when.items())))
        if key in seen:
            raise ConfigError(f"{where} ({source_object}): same source_object and when as an earlier entry, so it can never apply")
        seen.add(key)


# ---- the bundle ------------------------------------------------------------------------------------
def _read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _file_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


class OntologyBundle:
    def __init__(
        self,
        pins: OntologyPins,
        concepts: Mapping[str, ConceptDef],
        relationships: frozenset[str],
        vocabularies: Mapping[str, frozenset[str]],
        mappings: Mapping[str, SourceMapping],
        systems: Mapping[str, SystemDef] | None = None,
        state_tables: Mapping[tuple[str, str, str | None], Mapping[str, str]] | None = None,
        change_target_rules: Sequence[Any] = (),
    ) -> None:
        self.state_tables = state_tables or {}
        self.change_target_rules = tuple(change_target_rules)   # edge rules from the application packs' change-targets.yml (S5-79)
        self.pins = pins
        self.concepts = concepts
        self.relationships = relationships
        self.vocabularies = vocabularies
        self.mappings = mappings
        self.systems = systems or {}
        index: dict[tuple[str, str], list[str]] = {}
        for sid, system in self.systems.items():
            for source_system, ref in system.source_refs:
                index.setdefault((source_system, ref_key(ref)), []).append(sid)
        self._ref_index = {k: tuple(v) for k, v in index.items()}

    def systems_for(self, source_system: str, ref: str | None) -> tuple[SystemDef, ...]:
        """The registered systems whose `source_refs` name this source reference (OI-63). The only place a record is
        matched to a system: equal source system and equal reference (`ref_key`), nothing fuzzier. Empty when none."""
        if ref is None or not str(ref).strip():
            return ()
        return tuple(self.systems[i] for i in self._ref_index.get((str(source_system), ref_key(ref)), ()))

    def scope_of(self, record: Any) -> tuple[str, ...]:
        """The regulatory scope for a source record: the union of the matched systems' scopes, sorted. Empty when the
        record matches no system or the matched systems have no scope; never a guess."""
        found = self.systems_for(str(getattr(record, "source_system", "")), source_ref_of(record))
        return tuple(sorted({scope for system in found for scope in system.regulatory_scope}))

    def translate(self, source_system: str, attribute: str, value: Any, concept: str | None = None,
                  category: str | None = None) -> str | None:
        """The core value for a source state, from the project pack's tables (HLD 6 Table 10), or None when no rule covers it.
        A table for the concept wins over one for the attribute alone. Matching ignores case and surrounding space.
        `category` is the source's own coarse grouping of the state (Jira's status category: new, indeterminate, done).
        It is used only when no row names the state itself and only when the pack has a row `category:<value>`, so a
        pack opts in by writing those rows [P, S5-79]; without them an unknown state still quarantines as Q-STATE."""
        tables = (self.state_tables.get((source_system, attribute, concept)),
                  self.state_tables.get((source_system, attribute, None)))
        keys = [str(value).strip().lower()]
        if category is not None and str(category).strip():
            keys.append("category:" + str(category).strip().lower())
        for key in keys:                       # the state itself first, then its category
            for table in tables:
                if table is not None and key in table:
                    return table[key]
        return None

    @classmethod
    def load(
        cls,
        root: str | Path,
        pack_ids: Sequence[str] = (),
        *,
        allow_reference: bool = False,
        require_signed: bool = False,
        verification: Any = None,
    ) -> "OntologyBundle":
        """`verification` is a `usep.registry.verified.VerifiedCheckout`; with `require_signed` and none given, the
        checkout the registry client verified for `root` in this process is used, and without one the load fails."""
        root = Path(root)
        if require_signed and verification is None:
            from usep.registry.verified import lookup          # lazy: the registry imports this module
            verification = lookup(root)
            if verification is None:
                raise ConfigError(f"core ontology is not signed: {root} is not a checkout verified by the ontology "
                                  "registry, and ontology.require_signed is set")
        core_dir = root / "core"
        if not (core_dir / "pack.yml").is_file():
            raise ConfigError(f"no core ontology at {core_dir}")
        core_manifest = _read_yaml(core_dir / "pack.yml")
        core_version = str(core_manifest.get("version", ""))
        _parse_version(core_version)

        raw_concepts = _read_yaml(core_dir / "concepts.yml").get("concepts", [])
        raw_vocab = _read_yaml(core_dir / "vocabularies.yml")
        relationships = {r["id"] for r in _read_yaml(core_dir / "relationships.yml").get("relationships", [])}
        common = _read_yaml(core_dir / "common-attributes.yml")
        common_names = {a["name"] for a in common.get("node", {}).get("required", []) + common.get("node", {}).get("optional", [])}

        vocab: dict[str, set[str]] = {}
        for name, spec in raw_vocab.items():
            if isinstance(spec, Mapping) and isinstance(spec.get("values"), list):
                vocab[name] = {str(v["value"] if isinstance(v, Mapping) else v) for v in spec["values"]}

        defs: dict[str, tuple[str | None, list[dict[str, Any]]]] = {c["id"]: (None, c.get("attributes", [])) for c in raw_concepts}

        # The `signed` flag in pack.yml is not trusted; under require_signed the verified checkout decides (below).
        packs = cls._select_packs(root, pack_ids, core_version, allow_reference, False)
        if require_signed:
            verification.confirm(root, core_version,
                                 [(str(p["id"]), str(p["version"]), p["dir"].relative_to(root).as_posix() + "/") for p in packs],
                                 {rel: hashlib.sha256(_file_bytes(path)).hexdigest()
                                  for rel, path in cls._defining_files(root, packs)})
        seen_terms: dict[tuple[str, str], str] = {}
        for pack in packs:
            level, pdir = pack["level"], pack["dir"]
            concepts_file = pdir / "concepts.yml"
            if concepts_file.is_file():
                added = _read_yaml(concepts_file)
                for c in added.get("concepts", []):
                    key = (level, c["id"])
                    if key in seen_terms:
                        raise ConfigError(f"concept {c['id']} defined twice at level {level} by {seen_terms[key]} and {pack['id']} (CC-16)")
                    seen_terms[key] = pack["id"]
                    if c["id"] in defs:
                        raise ConfigError(f"pack {pack['id']} redefines concept {c['id']}")
                    defs[c["id"]] = (c.get("subclass_of"), c.get("attributes", []))
                relationships.update(r["id"] for r in added.get("relationships", []))
            vocab_file = pdir / "vocabularies.yml"
            if vocab_file.is_file():
                added_vocab = _read_yaml(vocab_file)
                for name, spec in (added_vocab.get("extends") or {}).items():
                    vocab.setdefault(name, set()).update(str(v) for v in spec.get("add", []))
                for term in added_vocab.get("terms") or []:   # a pack's own vocabulary, for its own concepts
                    key = (level, "vocab", term["id"])
                    if key in seen_terms:
                        raise ConfigError(f"vocabulary {term['id']} defined twice at level {level} by {seen_terms[key]} and {pack['id']} (CC-16)")
                    if term["id"] in vocab:
                        raise ConfigError(f"pack {pack['id']} redefines vocabulary {term['id']}")
                    seen_terms[key] = pack["id"]
                    vocab[term["id"]] = {str(v) for v in term.get("values", [])}

        cls._check_policies(core_dir, packs)
        concepts = cls._resolve_concepts(defs)
        mappings = cls._load_mappings(packs, concepts, common_names, relationships)
        systems = cls._load_systems(packs, concepts, vocab)
        state_tables = cls._load_state_tables(packs, concepts, vocab)
        pins = OntologyPins(
            core_version=core_version,
            packs=tuple(PackPin(p["id"], p["level"], p["version"]) for p in packs),
            digest=cls._digest(root, packs),
        )
        return cls(pins, concepts, frozenset(relationships), {k: frozenset(v) for k, v in vocab.items()}, mappings, systems,
                   state_tables, cls._load_change_targets(packs))

    @staticmethod
    def _load_change_targets(packs: Iterable[Mapping[str, Any]]) -> list[Any]:
        """Edge rules (`modifies`: Change to the Service it touches) from each application pack's `change-targets.yml`.
        A rule name is unique across packs: two packs naming one rule fail the load, like any same-level conflict (CC-16)."""
        from usep.edges.change_targets import load_change_target_rules   # lazy: the edges package imports the core models
        rules: dict[str, Any] = {}
        for pack in packs:
            if pack["level"] != "application":
                continue
            for rule in load_change_target_rules(pack["dir"]):
                if rule.name in rules:
                    raise ConfigError(f"change target rule {rule.name} is defined twice (pack {pack['id']})")
                rules[rule.name] = rule
        return [rules[k] for k in sorted(rules)]

    # ---- helpers ------------------------------------------------------------------------------------
    @staticmethod
    def _check_policies(core_dir: Path, packs: Iterable[Mapping[str, Any]]) -> None:
        """Policies only tighten, checked at load as well as in pack CI (HLD 6.1; CC-17; ADR-14): a copy that skipped CI must not
        loosen access. No layer may allow, no pack changes `default_decision` or `combine`, and a pack rule on the same
        condition as a core rule may not ask for fewer approvers, a lower tier or no change-board record."""
        core = _read_yaml(core_dir / "policies.yml") if (core_dir / "policies.yml").is_file() else {}
        if core.get("default_decision", "deny") != "deny" or core.get("combine", "deny_overrides") != "deny_overrides":
            raise ConfigError("core policies: default_decision must be deny and combine must be deny_overrides")
        core_rules = core.get("policies") or []
        for rule in core_rules:
            if rule.get("effect") not in _POLICY_EFFECTS:
                raise ConfigError(f"core policy {rule.get('id')}: effect {rule.get('effect')!r}: no layer may allow")
        for pack in packs:
            pfile = pack["dir"] / "policies.yml"
            if not pfile.is_file():
                continue
            data = _read_yaml(pfile)
            if data.get("default_decision", "deny") != "deny" or data.get("combine", "deny_overrides") != "deny_overrides":
                raise ConfigError(f"pack {pack['id']}: a pack cannot change default_decision or combine")
            for rule in data.get("policies") or []:
                if rule.get("effect") not in _POLICY_EFFECTS:
                    raise ConfigError(f"pack {pack['id']}: policy {rule.get('id')} has effect {rule.get('effect')!r}: policies only tighten")
                base = next((q.get("approvals") or {} for q in core_rules if q.get("when") == rule.get("when") and q.get("approvals")), {})
                why = _approval_problem(rule.get("approvals") or {}, base)
                if why:
                    raise ConfigError(f"pack {pack['id']}: policy {rule.get('id')}: {why}: policies only tighten")

    @staticmethod
    def _select_packs(root: Path, pack_ids: Sequence[str], core_version: str, allow_reference: bool, require_signed: bool) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for level_folder in set(_FOLDER_FOR_LEVEL.values()):
            base = root / "packs" / level_folder
            if not base.is_dir():
                continue
            for pdir in sorted(p for p in base.iterdir() if p.is_dir() and (p / "pack.yml").is_file()):
                manifest = _read_yaml(pdir / "pack.yml")
                found[str(manifest.get("id"))] = {**manifest, "dir": pdir}
        chosen: list[dict[str, Any]] = []
        for pack_id in pack_ids:
            manifest = found.get(pack_id)
            if manifest is None:
                raise ConfigError(f"pinned pack not found: {pack_id}")
            if manifest.get("level") not in LEVEL_ORDER:
                raise ConfigError(f"pack {pack_id}: unknown level {manifest.get('level')!r}")
            _parse_version(str(manifest.get("version", "")))
            if not satisfies(core_version, str(manifest.get("requires_core", ""))):
                raise ConfigError(f"pack {pack_id} needs core {manifest.get('requires_core')}, loaded core is {core_version}")
            if manifest.get("reference_only") and not allow_reference:
                raise ConfigError(f"pack {pack_id} is reference_only; set ontology.allow_reference_packs to use it")
            if require_signed and not manifest.get("signed"):
                raise ConfigError(f"pack {pack_id} is not signed and ontology.require_signed is set")
            if any(c["id"] == pack_id for c in chosen):
                raise ConfigError(f"pack {pack_id} is pinned twice")
            chosen.append(manifest)
        chosen.sort(key=lambda m: LEVEL_ORDER.index(m["level"]))   # least specific first; stable within a level
        return chosen

    @staticmethod
    def _resolve_concepts(defs: Mapping[str, tuple[str | None, list[dict[str, Any]]]]) -> dict[str, ConceptDef]:
        resolved: dict[str, ConceptDef] = {}

        def build(cid: str, trail: tuple[str, ...] = ()) -> ConceptDef:
            if cid in resolved:
                return resolved[cid]
            if cid in trail or cid not in defs:
                raise ConfigError(f"concept {cid} has an unknown or circular parent")
            parent_id, raw_attrs = defs[cid]
            attrs: dict[str, AttributeDef] = dict(build(parent_id, (*trail, cid)).attributes) if parent_id else {}
            for a in raw_attrs:
                ref = a.get("values_ref")
                attrs[a["name"]] = AttributeDef(
                    name=a["name"], type=str(a.get("type", "string")), required=bool(a.get("required")),
                    multi=bool(a.get("multi")), values_ref=str(ref).split(".", 1)[-1] if ref else None,
                )
            resolved[cid] = ConceptDef(cid, parent_id, attrs)
            return resolved[cid]

        for cid in defs:
            build(cid)
        return resolved

    @staticmethod
    def _load_mappings(packs: Iterable[Mapping[str, Any]], concepts: Mapping[str, ConceptDef], common_names: set[str],
                       relationships: frozenset[str] | set[str] = frozenset()) -> dict[str, SourceMapping]:
        out: dict[str, SourceMapping] = {}
        claimed: dict[tuple, tuple[str, str]] = {}                  # what a level already defined: (level, pack id)

        def claim(kind: str, key: Any, pack: Mapping[str, Any], where: str) -> bool:
            """True if this pack may set it. A more specific level wins over a less specific one (HLD 6.1); two packs at one
            level defining the same thing fail the load (CC-16)."""
            prev = claimed.get((kind, key))
            if prev is None:
                claimed[(kind, key)] = (pack["level"], pack["id"])
                return True
            if prev[0] == pack["level"] and prev[1] != pack["id"]:
                raise ConfigError(f"{where}: {kind} {key!r} is also defined by {prev[1]} at the same level (CC-16)")
            return False                                           # a more specific level already set it

        for pack in sorted(packs, key=lambda m: LEVEL_ORDER.index(m["level"]), reverse=True):   # most specific first
            mdir = pack["dir"] / "mappings"
            if not mdir.is_dir():
                continue
            for mfile in sorted(mdir.glob("*.yml")):
                data = _read_yaml(mfile)
                validate_mapping_file(mfile.name, data, concepts, relationships)
                system = str(data.get("source_system", mfile.stem))
                sm = out.setdefault(system, SourceMapping(system))
                if data.get("on_unmapped"):
                    if data["on_unmapped"] not in ("quarantine", "evidence"):
                        raise ConfigError(f"{mfile.name}: on_unmapped must be quarantine or evidence")
                    if claim("on_unmapped", system, pack, mfile.name):          # the most specific pack's choice stands
                        sm.on_unmapped = data["on_unmapped"]
                for m in data.get("mappings", []):
                    entity = m.get("entity")
                    if entity is not None and entity not in concepts:
                        raise ConfigError(f"{mfile.name}: maps to unknown concept {entity}")
                    role = m.get("role")
                    if role is not None and role not in _CARRIER_ROLES:
                        raise ConfigError(f"{mfile.name}: unknown role {role}")
                    fields = {str(k): str(v) for k, v in (m.get("fields") or {}).items()}
                    if entity is not None:
                        allowed = set(concepts[entity].attributes) | common_names
                        for key in fields:
                            if key not in allowed:
                                raise ConfigError(f"{mfile.name}: field {key} is not an attribute of {entity}")
                    when = {str(k): tuple(str(x) for x in (v or [])) for k, v in (m.get("when") or {}).items()}
                    mkey = (system, str(m["source_object"]), tuple(sorted(when.items())))
                    if not claim("mapping", mkey, pack, mfile.name):           # a more specific level already maps this
                        continue
                    sm.entries.append(MappingEntry(
                        source_object=str(m["source_object"]), when=when, entity=entity,
                        relationship=m.get("relationship"), role=role, fields=fields, pack_level=pack["level"],
                    ))
        return out

    @staticmethod
    def _load_state_tables(packs: Iterable[Mapping[str, Any]], concepts: Mapping[str, ConceptDef],
                           vocab: Mapping[str, set[str]]) -> dict[tuple[str, str, str | None], dict[str, str]]:
        """Source state -> core value, from each pack's `workflow.yml` (the project pack's job, HLD 6 Table 10).

        A section is a list of rows `{source_state, <attribute>: <core value>, concept: <optional>, source_system: <optional>}`. The core value must be in the
        attribute's vocabulary (fail closed: a wrong table fails the load, not the record). The most specific level wins; two packs at
        one level may not give the same state a value (CC-16)."""
        out: dict[tuple[str, str, str | None], dict[str, str]] = {}
        owner: dict[tuple, tuple[str, str]] = {}
        for pack in sorted(packs, key=lambda m: LEVEL_ORDER.index(m["level"]), reverse=True):   # most specific first
            wfile = pack["dir"] / "workflow.yml"
            if not wfile.is_file():
                continue
            data = _read_yaml(wfile)
            file_system = str(data.get("source_system", ""))
            for section, rows in data.items():
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, Mapping) or "source_state" not in row:
                        continue
                    system = str(row.get("source_system", file_system))
                    if not system:
                        raise ConfigError(f"{pack['id']}: workflow {section}: a row needs a source_system (its own or the file's)")
                    extra = set(row) - {"source_state", "concept", "source_system"}
                    if len(extra) != 1:
                        raise ConfigError(f"{pack['id']}: workflow {section}: a row names one core attribute besides source_state")
                    attr = next(iter(extra))
                    concept = row.get("concept")
                    if concept is not None and concept not in concepts:
                        raise ConfigError(f"{pack['id']}: workflow {section}: unknown concept {concept}")
                    holders = [concepts[concept]] if concept else list(concepts.values())
                    allowed: set[str] | None = None
                    for c in holders:
                        a = c.attributes.get(attr)
                        if a is not None and a.values_ref:
                            allowed = (allowed or set()) | set(vocab.get(a.values_ref, set()))
                    if allowed is None:
                        raise ConfigError(f"{pack['id']}: workflow {section}: no enumerated attribute {attr}")
                    value = str(row[attr])
                    if value not in allowed:
                        raise ConfigError(f"{pack['id']}: workflow {section}: {value!r} is not a value of {attr}")
                    state = str(row["source_state"]).strip().lower()
                    key = (system, attr, concept)
                    okey = (*key, state)
                    prev = owner.get(okey)
                    if prev is not None:
                        if prev[0] == pack["level"] and prev[1] != pack["id"]:
                            raise ConfigError(f"{pack['id']}: state {row['source_state']!r} for {attr} is also set by {prev[1]} "
                                              "at the same level (CC-16)")
                        continue                                    # a more specific level already set it
                    owner[okey] = (pack["level"], pack["id"])
                    out.setdefault(key, {})[state] = value
        return out

    @staticmethod
    def _load_systems(packs: Iterable[Mapping[str, Any]], concepts: Mapping[str, ConceptDef], vocab: Mapping[str, set[str]]) -> dict[str, SystemDef]:
        """Registered systems (HLD 6 Table 10), their source references and their regulatory scope (OI-63; S5-40).

        A row's `source_refs` is a list of `{source_system, ref}`; the source system must be one of the row's own
        `source_systems`. Two systems at one level may not claim one reference (CC-16); a more specific level wins, and
        the less specific system does not get that reference. An organization pack's `system-scopes.yml`
        (`system_scopes: [{system_id, add: [...]}]`) adds scopes to a registered system; it has no way to remove one.
        Every scope value must be in the pinned `regulatory_scope` vocabulary."""
        packs = list(packs)
        out: dict[str, SystemDef] = {}
        scopes = vocab.get(REGULATORY_SCOPE, set())
        claims: list[tuple[Mapping[str, Any], str, list[tuple[str, str]]]] = []
        for pack in packs:
            sfile = pack["dir"] / "systems.yml"
            if not sfile.is_file():
                continue
            for row in _read_yaml(sfile).get("systems", []):
                sid, core_type = str(row["system_id"]), str(row["core_type"])
                if core_type not in concepts:
                    raise ConfigError(f"{pack['id']}: system {sid} maps to unknown concept {core_type}")
                if sid in out:
                    raise ConfigError(f"system {sid} registered twice (by {pack['id']} and an earlier pack)")
                scope = tuple(str(x) for x in row.get(REGULATORY_SCOPE) or [])
                unknown = [x for x in scope if x not in scopes]
                if unknown:
                    raise ConfigError(f"{pack['id']}: system {sid} names regulatory scope {unknown[0]}, which no pinned pack defines")
                source_systems = tuple(str(x) for x in row.get("source_systems") or [])
                raw_refs = row.get("source_refs") or []
                if not isinstance(raw_refs, list):
                    raise ConfigError(f"{pack['id']}: system {sid}: source_refs must be a list")
                refs: list[tuple[str, str]] = []
                for index, ref in enumerate(raw_refs):
                    where = f"{pack['id']}: system {sid}: source_refs[{index}]"
                    if not isinstance(ref, Mapping) or set(ref) - SOURCE_REF_KEYS:
                        raise ConfigError(f"{where} must be a mapping of source_system and ref")
                    system, value = str(ref.get("source_system") or ""), str(ref.get("ref") or "").strip()
                    if not system or not value:
                        raise ConfigError(f"{where} needs a source_system and a ref")
                    if system not in source_systems:
                        raise ConfigError(f"{where}: unknown source system {system} (not one of the system's source_systems)")
                    refs.append((system, value))
                claims.append((pack, sid, refs))
                out[sid] = SystemDef(sid, core_type, source_systems, scope, str(row.get("status", "")))

        owner: dict[tuple[str, str], tuple[str, str, str]] = {}      # (source system, ref key) -> (level, pack id, system)
        won: dict[str, list[tuple[str, str]]] = {sid: [] for sid in out}
        for pack, sid, refs in sorted(claims, key=lambda c: LEVEL_ORDER.index(c[0]["level"]), reverse=True):   # most specific first
            for system, value in refs:
                key = (system, ref_key(value))
                prev = owner.get(key)
                if prev is None:
                    owner[key] = (pack["level"], pack["id"], sid)
                    won[sid].append((system, value))
                elif prev[0] == pack["level"]:
                    raise ConfigError(f"{pack['id']}: {system} reference {value!r} of system {sid} is also claimed by system "
                                      f"{prev[2]} ({prev[1]}) at the same level (CC-16)")
                # else: a more specific level already gave this reference to another system, and it wins

        added: dict[str, set[str]] = {}
        for pack in packs:
            afile = pack["dir"] / SYSTEM_SCOPE_FILE
            if not afile.is_file():
                continue
            if pack["level"] != "organization":
                raise ConfigError(f"{pack['id']}: {SYSTEM_SCOPE_FILE} belongs to an organization pack, not a {pack['level']} pack")
            data = _read_yaml(afile)
            if not isinstance(data, Mapping) or set(data) - {"system_scopes"}:
                raise ConfigError(f"{pack['id']}: {SYSTEM_SCOPE_FILE} holds only system_scopes")
            rows = data.get("system_scopes") or []
            if not isinstance(rows, list):
                raise ConfigError(f"{pack['id']}: system_scopes must be a list")
            for index, row in enumerate(rows):
                where = f"{pack['id']}: system_scopes[{index}]"
                if not isinstance(row, Mapping):
                    raise ConfigError(f"{where} must be a mapping")
                bad = sorted(set(row) - SYSTEM_SCOPE_KEYS)
                if bad:
                    raise ConfigError(f"{where}: unknown key {bad[0]!r}: an organization pack only adds a scope, never removes one")
                sid = str(row.get("system_id") or "")
                if sid not in out:
                    raise ConfigError(f"{where}: system {sid!r} is not registered by a pinned pack")
                values = row.get("add") or []
                if not isinstance(values, list) or not values:
                    raise ConfigError(f"{where}: add must be a non-empty list of scopes")
                unknown = [str(x) for x in values if str(x) not in scopes]
                if unknown:
                    raise ConfigError(f"{where}: system {sid} names regulatory scope {unknown[0]}, which no pinned pack defines")
                added.setdefault(sid, set()).update(str(x) for x in values)

        return {sid: replace(d, regulatory_scope=tuple(sorted(set(d.regulatory_scope) | added.get(sid, set()))),
                             source_refs=tuple(won[sid]))
                for sid, d in out.items()}

    @staticmethod
    def _defining_files(root: Path, packs: Iterable[Mapping[str, Any]]) -> list[tuple[str, Path]]:
        """(relative POSIX path, path) of every file that defines the pinned ontology, sorted by relative path."""
        files: list[Path] = []
        for sub in ("core", "templates"):
            files += [p for p in (root / sub).rglob("*") if p.is_file() and p.name != ".gitkeep"]
        files += [p for p in (root / "shapes").rglob("*.ttl")]
        for pack in packs:
            files += [p for p in pack["dir"].rglob("*") if p.is_file()]
        return sorted(((p.relative_to(root).as_posix(), p) for p in set(files)), key=lambda t: t[0])

    @classmethod
    def _digest(cls, root: Path, packs: Iterable[Mapping[str, Any]]) -> str:
        h = hashlib.sha256()
        for rel, path in cls._defining_files(root, packs):
            h.update(rel.encode("utf-8") + b"\0")
            h.update(_file_bytes(path) + b"\0")
        return h.hexdigest()


def build_ontology(config: Config, *, client: Any = None) -> OntologyBundle | None:
    """The tenant's ontology bundle, or None when neither a registry nor `ontology.dir` is configured (gate G1 off).

    With `ontology.registry.adapter` set (S5-25) the bundle is the tenant's (`tenant_id`) pinned release set, fetched,
    signature-checked against the trust store and loaded from the verified checkout (`usep.ontology.registry_source`);
    the last good checkout is served only when the registry is unreachable. `client` injects a `RegistryClient`.
    Without a registry the bundle is read from the plain folder `ontology.dir` (packs `ontology.packs`); a relative dir
    is tried against the current directory, then against the repository root. `ontology.require_signed: true` with no
    registry fails closed: a plain folder has no signatures to verify."""
    from usep.ontology.registry_source import build_registry_client, registry_configured

    if client is not None or registry_configured(config):
        client = client if client is not None else build_registry_client(config)
        return client.load(str(config.require("tenant_id"))).bundle
    if config.get("ontology.require_signed", False):
        raise ConfigError("ontology.require_signed is true but ontology.registry.adapter is not set: only a checkout "
                          "the registry verified may load (S5-24, S5-25)")
    raw = config.get("ontology.dir")
    if not raw:
        return None
    root = Path(str(raw))
    if not root.is_absolute() and not root.is_dir():
        root = Path(__file__).resolve().parents[3] / root
    return OntologyBundle.load(
        root,
        list(config.get("ontology.packs") or []),
        allow_reference=bool(config.get("ontology.allow_reference_packs", False)),
        require_signed=bool(config.get("ontology.require_signed", False)),
    )
