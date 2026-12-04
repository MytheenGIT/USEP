"""Ontology read model for the console (S5-66): the OntologyDto, the Graphify export, the fixture and the signed flag."""
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from helpers.registry_rig import ONTOLOGY, PACKS, TENANT, make_rig
from usep.core.config import Config
from usep.core.errors import ConfigError
from usep.ontology.bundle import OntologyBundle
from usep.ontology.view import (
    OntologyReadModel, build_ontology_read_model, load_ontology_dto, ontology_dto, ontology_graphify,
)

ROOT = Path(__file__).resolve().parents[2]
LOCAL = yaml.safe_load((ROOT / "config" / "local.yaml").read_text(encoding="utf-8"))["ontology"]
DTO_KEYS = {"ontology_version", "digest", "packs", "domains", "concepts", "relationships", "vocabularies", "templates",
            "policies", "glossary"}
IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "tests", "tools")


@pytest.fixture(scope="module")
def dto():
    return load_ontology_dto(ONTOLOGY, LOCAL["packs"], allow_reference=True)


def test_the_dto_has_the_contract_keys_and_the_bundle_digest(dto):
    bundle = OntologyBundle.load(ONTOLOGY, LOCAL["packs"], allow_reference=True)
    assert set(dto) == DTO_KEYS
    assert dto["digest"] == bundle.pins.digest and dto["ontology_version"] == bundle.pins.core_version
    assert [c["id"] for c in dto["concepts"]] == sorted(bundle.concepts)
    assert {r["id"] for r in dto["relationships"]} == set(bundle.relationships)
    assert set(dto["vocabularies"]) == set(bundle.vocabularies)
    assert dto["domains"] and dto["templates"] and dto["policies"]
    for p in dto["packs"]:
        assert set(p) == {"id", "level", "version", "status", "signed", "reference_only"}


def test_packs_are_core_then_the_pinned_ones_and_reference_only_is_flagged(dto):
    ids = [p["id"] for p in dto["packs"]]
    assert ids[0] == "core" and set(ids[1:]) == set(LOCAL["packs"])
    assert not dto["packs"][0]["reference_only"]
    assert all(p["reference_only"] for p in dto["packs"][1:])
    assert not any(p["signed"] for p in dto["packs"])           # a plain folder is never signed, whatever pack.yml says


def test_an_inherited_attribute_shows_where_it_is_defined(dto):
    by_id = {c["id"]: c for c in dto["concepts"]}
    app = by_id["Application"]
    assert app["parent"] == "Service" and app["level"] == "application" and app["pack_id"] == "app.app-reference"
    assert app["domain"] == "architecture"                      # a pack concept takes its parent's domain
    owners = {a["name"]: a["defined_in"] for a in app["attributes"]}
    assert owners["name"] == "Service" and owners["criticality"] == "Service"
    kpi = by_id["KPI"]
    assert kpi["parent"] == "Control" and {a["defined_in"] for a in kpi["attributes"]} == {"Control"}
    assert by_id["Service"]["level"] == "core" and by_id["Service"]["pack_id"] == "core"


def test_relationships_vocabularies_templates_and_policies(dto):
    rel = {r["id"]: r for r in dto["relationships"]}
    assert rel["owns"]["from"] == ["Team"] and rel["owns"]["level"] == "core" and rel["owns"]["same_type"] is False
    assert "GOVERNED_BY" not in rel and all(r["from"] and r["to"] for r in dto["relationships"])   # OI-159: no empty-ended relationship
    assert dto["vocabularies"]["criticality"] == ["tier_1", "tier_2", "tier_3"]
    assert "pci_dss" in dto["vocabularies"]["regulatory_scope"]
    assert {"name": "owner_of", "pack_id": "core", "max_depth": 1, "fanout_cap": 200} in dto["templates"]
    assert {p["effect"] for p in dto["policies"]} <= {"deny", "require_approval", "restrict_to_owners"}


def test_no_tenant_data_and_no_secrets_in_the_dto(dto):
    text = json.dumps(dto).lower()
    for word in ("tenant_id", "password", "secret", "private_key", "signature_ref"):
        assert word not in text


def test_pack_selection_is_the_loaders():
    with pytest.raises(ConfigError):                                    # a reference pack is refused without the flag
        load_ontology_dto(ONTOLOGY, LOCAL["packs"], allow_reference=False)
    with pytest.raises(ConfigError):
        load_ontology_dto(ONTOLOGY, ["org.no-such-pack"], allow_reference=True)
    assert load_ontology_dto(ONTOLOGY, [], allow_reference=True)["packs"][1:] == []


def test_the_digest_changes_with_any_definition(tmp_path):
    root = tmp_path / "ontology"
    shutil.copytree(ONTOLOGY, root, ignore=IGNORE)
    before = load_ontology_dto(root, PACKS, allow_reference=True)["digest"]
    f = root / "core" / "domains.yml"
    f.write_text(f.read_text(encoding="utf-8") + "\n# edit\n", encoding="utf-8")
    assert load_ontology_dto(root, PACKS, allow_reference=True)["digest"] != before


def test_signed_comes_from_the_registry_verification_not_pack_yml(tmp_path):
    rig = make_rig(tmp_path)
    rig.publish_all()
    rig.registry.append_pin(TENANT, "0", [("org.org-reference", "0"), ("app.app-reference", "0.1.0")], "test", "pin")
    result = rig.client().load(TENANT)
    signed = ontology_dto(result.bundle, result.checkout.root, verification=result.checkout)
    assert all(p["signed"] for p in signed["packs"]) and signed["digest"] == result.bundle.pins.digest
    # the same checkout seen with no verification record at all
    from usep.registry import verified
    saved = dict(verified._VERIFIED)
    verified._VERIFIED.clear()
    try:
        assert not any(p["signed"] for p in ontology_dto(result.bundle, result.checkout.root)["packs"])
    finally:
        verified._VERIFIED.update(saved)
    # a file changed after verification: nothing counts as signed
    f = result.checkout.root / "core" / "domains.yml"
    f.write_text(f.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
    tampered = ontology_dto(result.bundle, result.checkout.root, verification=result.checkout)
    assert not any(p["signed"] for p in tampered["packs"])


def test_a_pack_yml_that_claims_signed_is_ignored(tmp_path):
    root = tmp_path / "ontology"
    shutil.copytree(ONTOLOGY, root, ignore=IGNORE)
    for f in root.rglob("pack.yml"):
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        data["signed"] = True
        f.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    assert not any(p["signed"] for p in load_ontology_dto(root, PACKS, allow_reference=True)["packs"])


# ---- Graphify ----------------------------------------------------------------------------------------------
def test_graphify_has_concept_nodes_relationship_links_and_is_a(dto):
    g = ontology_graphify(dto)
    assert g["directed"] is True and set(g) == {"directed", "multigraph", "graph", "nodes", "links", "hyperedges"}
    assert [n["id"] for n in g["nodes"]] == sorted(c["id"] for c in dto["concepts"])
    assert g["graph"]["ontology_digest"] == dto["digest"] and g["graph"]["ontology_version"] == dto["ontology_version"]
    assert g["graph"]["reference_only"] is True and f"core@{dto['ontology_version']}" in g["graph"]["packs"]
    relations = {(link["source"], link["relation"], link["target"]) for link in g["links"]}
    assert ("Team", "owns", "Service") in relations and ("Application", "is_a", "Service") in relations
    ids = {n["id"] for n in g["nodes"]}
    assert all(link["source"] in ids and link["target"] in ids for link in g["links"])
    node = next(n for n in g["nodes"] if n["id"] == "Application")
    assert node["type"] == "Application" and node["metadata"]["owners_only"] is False
    assert node["metadata"]["parent"] == "Service"
    assert ontology_graphify(dto) == g                                   # deterministic


def test_graphify_reference_only_false_when_no_pack_is_reference():
    g = ontology_graphify(load_ontology_dto(ONTOLOGY, [], allow_reference=True))
    assert g["graph"]["reference_only"] is False


# ---- the fixture script ------------------------------------------------------------------------------------
def test_a_generated_fixture_equals_fresh_output(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import export_ontology_json as script
    finally:
        sys.path.pop(0)
    out, graph_out = script.write(tmp_path / "fx" / "ontology.json")
    dto, graph = script.build()
    assert json.loads(out.read_text(encoding="utf-8")) == dto
    assert json.loads(graph_out.read_text(encoding="utf-8")) == graph
    assert out.read_bytes().endswith(b"\n") and b"\r" not in out.read_bytes()
    fixtures = ROOT / "ui" / "src" / "shared" / "api" / "fixtures"
    if (fixtures / "ontology.json").is_file():                           # present once the UI port has generated it
        hint = "stale UI fixture: run  python scripts/export_ontology_json.py  from usep/"
        assert (fixtures / "ontology.json").read_bytes() == out.read_bytes(), hint
        assert (fixtures / "ontology.graphify.json").read_bytes() == graph_out.read_bytes(), hint


# ---- the read model ----------------------------------------------------------------------------------------
def test_the_read_model_loads_once_and_reloads_on_refresh():
    calls = []

    def loader():
        calls.append(1)
        return load_ontology_dto(ONTOLOGY, [], allow_reference=True)
    model = OntologyReadModel(loader, "t1")
    assert not calls
    assert model.dto() is model.dto() and model.graphify() is model.graphify() and len(calls) == 1
    first = model.dto()
    assert model.refresh() == first["digest"] and len(calls) == 2 and model.dto() is first   # same digest, same objects


def test_build_read_model_from_config_and_none_when_unconfigured():
    cfg = Config({"tenant_id": "t1", "ontology": {"dir": str(ONTOLOGY), "packs": LOCAL["packs"],
                                                  "allow_reference_packs": True}})
    model = build_ontology_read_model(cfg)
    assert model.tenant_id == "t1" and len(model.dto()["concepts"]) > 10
    assert build_ontology_read_model(Config({"tenant_id": "t1"})) is None
    with pytest.raises(ConfigError):
        build_ontology_read_model(Config({"ontology": {"dir": str(ONTOLOGY), "require_signed": True}}))
