"""The ontology as a read model for the console (definitions only: no tenant data, no source data, no secrets).

Two outputs, both pure data and both built from the same pinned folder the pipeline loads (S5-66):

- `ontology_dto(...)`: the `OntologyDto` of the UI brief (concepts with inherited attributes and `defined_in`,
  relationships with endpoints, vocabularies, query templates, policies, glossary, packs with status and signed).
- `ontology_graphify(dto)`: the same definitions as a Graphify `graph.json` (concepts are nodes, relationship types
  are links, `is_a` joins a pack concept to its parent). JSON only; the `graphifyy` package is not imported.

`OntologyBundle` is lean on purpose (the gate needs concepts, attributes, relationship ids, vocabularies, mappings and
systems), so the facts the console needs on top (relationship endpoints, descriptions, domains, levels, templates,
policies, glossary, pack manifests) are read here from the YAML files of the pinned packs. Pack selection, reference-only
refusal, version checks, the digest and the registry check all come from `OntologyBundle.load`: this module never picks
packs itself, it asks the bundle which packs are pinned and reads those folders. The digest in the output is the
bundle's digest.

`signed` is never taken from `pack.yml`. It is true only when the registry client verified the checkout and every file
re-hashes to a signed release (`usep.registry.verified`), the same test `ontology.require_signed` applies at load.

Proposal [P] (S5-66): the DTO contract is the one in the UI brief of the ontology-ui-graphify branch; the Graphify field
names are those of Graphify 0.9.119, as written by that branch (not read from a published schema).
"""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

import yaml

from usep.core.config import Config
from usep.core.errors import ConfigError
from usep.ontology.bundle import LEVEL_ORDER, OntologyBundle, _file_bytes, _read_yaml

CORE = "core"
IS_A = "is_a"                       # a pack concept is a subclass of another concept; not a relationship type
GRAPHIFY_VERSION = "0.9.119"
GRAPHIFY_SCHEMA_VERSION = 1
GRAPH_KIND = "ontology-types"
_SKIP_VOCABULARIES = frozenset({"domains"})     # the domain list has its own key in the DTO


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _vocab_values(spec: Any) -> list[str]:
    values = spec.get("values") if isinstance(spec, Mapping) else None
    return [str(v["value"] if isinstance(v, Mapping) else v) for v in _list(values)]


def _signed_flags(root: Path, core_version: str, packs: list[Mapping[str, Any]], verification: Any) -> tuple[bool, set[str]]:
    """(core signed, ids of signed packs). Only a registry-verified checkout whose files all re-hash to signed releases
    counts; any failure means nothing is signed. The `signed` field of pack.yml is not read."""
    if verification is None:
        from usep.registry.verified import lookup
        verification = lookup(root)
    if verification is None:
        return False, set()
    prefixed = [(str(p["id"]), str(p["version"]), p["dir"].relative_to(root).as_posix() + "/") for p in packs]
    try:
        verification.confirm(root, core_version, prefixed,
                             {rel: hashlib.sha256(_file_bytes(path)).hexdigest()
                              for rel, path in OntologyBundle._defining_files(root, packs)})
    except ConfigError:
        return False, set()
    return True, {pid for pid, _, _ in prefixed}


def ontology_dto(bundle: OntologyBundle, root: str | Path, *, verification: Any = None) -> dict[str, Any]:
    """The `OntologyDto` for the pinned ontology of `bundle`, whose files are under `root`.

    `verification` is the registry's `VerifiedCheckout` for `root`; without it the one the registry client recorded
    for this process is used, and without either every `signed` flag is false."""
    root = Path(root)
    core_dir = root / CORE
    core_manifest = _read_yaml(core_dir / "pack.yml")
    core_version = bundle.pins.core_version
    # the same selection the bundle made: its pinned ids, folders found under root (reference-only already accepted)
    packs = OntologyBundle._select_packs(root, [p.id for p in bundle.pins.packs], core_version, True, False)
    core_signed, signed_packs = _signed_flags(root, core_version, packs, verification)

    # ---- concepts ---------------------------------------------------------------------------------------
    raw: dict[str, dict[str, Any]] = {}
    for c in _list(_read_yaml(core_dir / "concepts.yml").get("concepts")):
        raw[c["id"]] = {**c, "_level": CORE, "_pack": CORE}
    relationships: list[dict[str, Any]] = [
        {"id": r["id"], "from": [str(x) for x in _list(r.get("from"))], "to": [str(x) for x in _list(r.get("to"))],
         "level": CORE, "same_type": bool(r.get("same_type", False))}
        for r in _list(_read_yaml(core_dir / "relationships.yml").get("relationships"))]
    vocabularies: dict[str, list[str]] = {
        k: _vocab_values(spec) for k, spec in _read_yaml(core_dir / "vocabularies.yml").items()
        if isinstance(spec, Mapping) and isinstance(spec.get("values"), list)}
    policies = [{"id": str(p["id"]), "effect": str(p["effect"]), "level": CORE}
                for p in _list(_read_yaml(core_dir / "policies.yml").get("policies"))]
    templates = [_template(path, CORE) for path in sorted((root / "templates").glob("*.yml"))]
    glossary: dict[str, str] = {}
    domains = [str(d["id"]) for d in _list(_read_yaml(core_dir / "domains.yml").get("domains"))]

    for pack in packs:                                           # least specific level first, as the bundle applies them
        pdir, level, pid = pack["dir"], str(pack["level"]), str(pack["id"])
        cfile = pdir / "concepts.yml"
        if cfile.is_file():
            data = _read_yaml(cfile)
            for c in _list(data.get("concepts")):
                raw[c["id"]] = {**c, "_level": level, "_pack": pid}
            relationships += [{"id": r["id"], "from": [str(x) for x in _list(r.get("from"))],
                               "to": [str(x) for x in _list(r.get("to"))], "level": level,
                               "same_type": bool(r.get("same_type", False))} for r in _list(data.get("relationships"))]
        vfile = pdir / "vocabularies.yml"
        if vfile.is_file():
            data = _read_yaml(vfile)
            for name, spec in (data.get("extends") or {}).items():
                vocabularies.setdefault(name, []).extend(str(v) for v in _list(spec.get("add")) if str(v) not in vocabularies.get(name, []))
            for term in _list(data.get("terms")):
                vocabularies[str(term["id"])] = [str(v) for v in _list(term.get("values"))]
        pfile = pdir / "policies.yml"
        if pfile.is_file():
            policies += [{"id": str(p["id"]), "effect": str(p["effect"]), "level": level}
                         for p in _list(_read_yaml(pfile).get("policies"))]
        tdir = pdir / "templates"
        if tdir.is_dir():
            templates += [_template(path, pid) for path in sorted(tdir.glob("*.yml"))]
        gfile = pdir / "glossary.yml"
        if gfile.is_file():
            for term in _list(_read_yaml(gfile).get("terms")):
                if isinstance(term, Mapping) and term.get("term") and term.get("maps_to") in bundle.concepts:
                    glossary[str(term["term"])] = str(term["maps_to"])

    def chain(cid: str) -> list[str]:
        out, cur = [], cid
        while cur and cur in raw and cur not in out:
            out.append(cur)
            cur = raw[cur].get("subclass_of")
        return out

    concepts = []
    for cid in sorted(bundle.concepts):
        definition, parent = raw[cid], bundle.concepts[cid].parent
        own = {cid_: {a["name"] for a in _list(raw[cid_].get("attributes"))} for cid_ in chain(cid)}
        attributes = []
        for name, attr in bundle.concepts[cid].attributes.items():       # the bundle's order: parent's first
            owner = next((c for c in chain(cid) if name in own[c]), cid)
            attributes.append({"name": name, "type": attr.type, "required": attr.required, "multi": attr.multi,
                               "values_ref": attr.values_ref, "defined_in": owner})
        domain = next((raw[c].get("domain") for c in chain(cid) if raw[c].get("domain")), None)
        concepts.append({"id": cid, "domain": domain, "level": definition["_level"], "pack_id": definition["_pack"],
                         "parent": parent, "description": str(definition.get("description", "")),
                         "role_only": bool(definition.get("role_only", False)), "attributes": attributes})

    known = set(bundle.vocabularies)
    return {
        "ontology_version": core_version,
        "digest": bundle.pins.digest,
        "packs": [{"id": CORE, "level": CORE, "version": core_version, "status": str(core_manifest.get("status", "")),
                   "signed": core_signed, "reference_only": bool(core_manifest.get("reference_only", False))},
                  *[{"id": str(p["id"]), "level": str(p["level"]), "version": str(p["version"]),
                     "status": str(p.get("status", "")), "signed": str(p["id"]) in signed_packs,
                     "reference_only": bool(p.get("reference_only", False))} for p in packs]],
        "domains": domains,
        "concepts": concepts,
        "relationships": sorted(relationships, key=lambda r: r["id"]),
        "vocabularies": {k: v for k, v in sorted(vocabularies.items()) if k in known and k not in _SKIP_VOCABULARIES},
        "templates": sorted(templates, key=lambda t: (t["name"], t["pack_id"])),
        "policies": policies,
        "glossary": dict(sorted(glossary.items())),
    }


def _template(path: Path, pack_id: str) -> dict[str, Any]:
    data = _read_yaml(path)
    limits = data.get("limits") or {}
    return {"name": str(data.get("name", path.stem)), "pack_id": pack_id,
            "max_depth": int(limits.get("max_depth", 0)), "fanout_cap": int(limits.get("fanout_cap", 0))}


def load_ontology_dto(root: str | Path, pack_ids: list[str], *, allow_reference: bool = False,
                      require_signed: bool = False, verification: Any = None) -> dict[str, Any]:
    """Load the folder with the gate's loader (same checks, same digest), then build the DTO."""
    bundle = OntologyBundle.load(root, pack_ids, allow_reference=allow_reference, require_signed=require_signed,
                                 verification=verification)
    return ontology_dto(bundle, root, verification=verification)


# ---- Graphify -----------------------------------------------------------------------------------------------
def ontology_graphify(dto: Mapping[str, Any]) -> dict[str, Any]:
    """Graphify `graph.json` for the ontology in `dto`: concepts are nodes, relationship types are links (one per
    allowed from/to pair), `is_a` links a concept to its parent. Stamped with the version, digest and packs it was built
    from, and `reference_only` when any pack is. Definitions only; nothing here is owners-only. Sorted, so the same
    ontology gives the same bytes."""
    version, digest = dto["ontology_version"], dto["digest"]
    ref = f"ontology://{digest[:12]}"
    ids = {c["id"] for c in dto["concepts"]}
    nodes = []
    for c in dto["concepts"]:
        nodes.append({
            "id": c["id"], "label": c["id"], "norm_label": c["id"].lower(), "file_type": "code", "type": c["id"],
            "source_file": "usep://ontology", "source_location": f"{c['pack_id']}/{c['id']}",
            "metadata": {"concept": c["id"], "kind": "concept", "domain": c["domain"], "level": c["level"],
                         "pack_id": c["pack_id"], "parent": c["parent"], "description": c["description"],
                         "role_only": c["role_only"], "attribute_names": [a["name"] for a in c["attributes"]],
                         "labels": [x for x in (c["domain"], c["level"], c["pack_id"]) if x],
                         "versions": {"ontology_version": version}, "sensitivity": 0, "owners_only": False}})

    def link(source: str, target: str, relation: str, where: str) -> dict[str, Any]:
        return {"source": source, "target": target, "relation": relation, "confidence": "EXTRACTED",
                "confidence_score": 1.0, "source_file": "usep://graph", "source_location": f"{ref}/{where}",
                "weight": 1.0, "metadata": {"edge_id": f"{relation}:{source}:{target}", "source_system": "ontology"}}

    links = [link(s, t, r["id"], f"relationships/{r['id']}")
             for r in dto["relationships"] for s in r["from"] for t in r["to"] if s in ids and t in ids]
    links += [link(c["id"], c["parent"], IS_A, f"concepts/{c['id']}") for c in dto["concepts"]
              if c["parent"] and c["parent"] in ids]
    return {
        "directed": True, "multigraph": False,
        "graph": {"schema_version": GRAPHIFY_SCHEMA_VERSION, "graphify_version": GRAPHIFY_VERSION, "kind": GRAPH_KIND,
                  "ontology_version": version, "ontology_digest": digest,
                  "reference_only": any(p["reference_only"] for p in dto["packs"]),
                  "packs": [f"{p['id']}@{p['version']}" for p in dto["packs"]]},
        "nodes": sorted(nodes, key=lambda d: d["id"]),
        "links": sorted(links, key=lambda d: (d["source"], d["relation"], d["target"])),
        "hyperedges": [],
    }


# ---- the read model the gateway serves --------------------------------------------------------------------------
class OntologyReadModel:
    """The DTO and the Graphify graph of one tenant's pinned ontology, built once and held by digest. `loader` returns
    the DTO (so a registry load, a folder load or a test double all fit). A failed load is not cached. `refresh()`
    reloads, for instance after an `ontology.release` event; an unchanged digest keeps the cached objects."""

    def __init__(self, loader: Callable[[], dict[str, Any]], tenant_id: str | None = None) -> None:
        self._loader, self.tenant_id = loader, tenant_id
        self._lock = threading.Lock()
        self._by_digest: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self._current: str | None = None

    def _ensure(self, reload: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        with self._lock:
            if self._current is None or reload:
                dto = self._loader()
                if dto["digest"] not in self._by_digest:
                    self._by_digest = {dto["digest"]: (dto, ontology_graphify(dto))}     # keep only the current digest
                self._current = dto["digest"]
            return self._by_digest[self._current]

    def refresh(self) -> str:
        return self._ensure(reload=True)[0]["digest"]

    def dto(self) -> dict[str, Any]:
        return self._ensure()[0]

    def graphify(self) -> dict[str, Any]:
        return self._ensure()[1]

    @property
    def digest(self) -> str:
        return self.dto()["digest"]


def build_ontology_read_model(config: Config, *, client: Any = None) -> OntologyReadModel | None:
    """The read model for the tenant in `config`, or None when no ontology is configured (the gateway then answers 503).

    Pins come from config as they do for gate G1: with `ontology.registry.adapter` the tenant's verified checkout
    (its `signed` flags are then true); otherwise the folder `ontology.dir` with `ontology.packs` and
    `ontology.allow_reference_packs`. `ontology.require_signed` with no registry fails closed, as in `build_ontology`.
    Nothing is read until the first request."""
    from usep.ontology.registry_source import REPO_ROOT, build_registry_client, registry_configured

    tenant = config.get("tenant_id")
    tenant = str(tenant) if tenant else None
    if client is not None or registry_configured(config):
        registry = client if client is not None else build_registry_client(config)
        if tenant is None:
            raise ConfigError("tenant_id is required to read the tenant's pinned ontology from the registry")

        def from_registry() -> dict[str, Any]:
            result = registry.load(tenant)
            return ontology_dto(result.bundle, result.checkout.root, verification=result.checkout)
        return OntologyReadModel(from_registry, tenant)
    if config.get("ontology.require_signed", False):
        raise ConfigError("ontology.require_signed is true but ontology.registry.adapter is not set: only a checkout "
                          "the registry verified may load (S5-24, S5-25)")
    raw = config.get("ontology.dir")
    if not raw:
        return None
    root = Path(str(raw))
    if not root.is_absolute() and not root.is_dir():
        root = REPO_ROOT / root
    packs = list(config.get("ontology.packs") or [])
    allow = bool(config.get("ontology.allow_reference_packs", False))
    return OntologyReadModel(lambda: load_ontology_dto(root, packs, allow_reference=allow), tenant)


__all__ = ["OntologyReadModel", "build_ontology_read_model", "load_ontology_dto", "ontology_dto", "ontology_graphify"]
