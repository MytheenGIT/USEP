"""Core 0.3.0, the flagship meaning (OI-59, OI-106, OI-58, OI-143; handoff decisions O1, O2, O3):
the relationship `modifies` (Change -> Service, API, DataAsset), `Application` as an application-pack subclass of Service,
`KPI` as an organization-pack subclass of Control, the three flagship templates and the change-target table."""
import sys
from pathlib import Path

import pytest
import yaml
from rdflib import Graph, Literal, Namespace, RDF, XSD

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_ontology as co  # noqa: E402

USEP = Namespace("https://usep.invalid/ontology/core#")
EX = Namespace("https://usep.invalid/synthetic#")
FIXTURE = ROOT / "tests" / "fixtures" / "valid-minimal.ttl"


def read(rel):
    return yaml.safe_load((ROOT / rel).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def shapes():
    return co.check_shapes(co.Report(), co.check_core(co.Report()))


@pytest.fixture()
def data():
    return Graph().parse(FIXTURE, format="turtle")


def add_entity(data, node, concept, entity_hex, domain="product", **extra):
    data.add((node, RDF.type, USEP[concept]))
    for name, value in {"tenant_id": "01930000-0000-7000-8000-000000000001",
                        "entity_id": f"01930000-0000-5000-8000-0000000000{entity_hex}", "domain": domain,
                        "source_system": "git", "source_id": f"synthetic:{entity_hex}",
                        "source_version": "2026-11-01T00:00:00.000Z#9", "name": f"Synthetic {concept}", **extra}.items():
        data.add((node, USEP[name], Literal(value)))
    data.add((node, USEP.sensitivity, Literal(1)))
    for name in ("valid_from", "recorded_at"):
        data.add((node, USEP[name], Literal("2026-11-01T00:00:00.000Z", datatype=XSD.dateTime)))
    return node


# ---- core version and the relationship ----------------------------------------------------------------------------------
def test_the_core_is_version_0_3_0_and_stays_additive_only():
    manifest = read("core/pack.yml")
    assert manifest["version"] == "0.3.0" and manifest["additive_only"] is True


def test_modifies_runs_from_a_change_to_a_service_api_or_data_asset():
    rels = {r["id"]: r for r in read("core/relationships.yml")["relationships"]}
    assert len(rels) == 13 and "modifies" in co.CORE_RELATIONSHIPS
    assert rels["modifies"]["from"] == ["Change"] and rels["modifies"]["to"] == ["Service", "API", "DataAsset"]
    assert rels["implements"]["to"] == ["Requirement", "Decision"]          # unchanged: the addition redefines nothing


def test_every_core_relationship_has_both_endpoint_shapes(shapes):
    rep = co.Report()
    co.check_shapes(rep, co.check_core(co.Report()))
    assert rep.errors == []
    assert (USEP.ModifiesFrom, None, None) in shapes and (USEP.ModifiesTo, None, None) in shapes


def test_a_change_may_modify_a_service_and_an_api(data, shapes):
    change = add_entity(data, EX["chg-1"], "Change", "e1")
    data.add((change, USEP.modifies, EX["svc-checkout"]))
    data.add((change, USEP.modifies, EX["api-charges"]))
    ok, text = co.conforms(data, shapes)
    assert ok, text


def test_modifies_from_a_service_fails(data, shapes):
    data.add((EX["svc-checkout"], USEP.modifies, EX["api-charges"]))
    ok, text = co.conforms(data, shapes)
    assert not ok and "modifies must start at a Change" in text


def test_modifies_pointing_at_a_team_fails(data, shapes):
    change = add_entity(data, EX["chg-1"], "Change", "e1")
    data.add((change, USEP.modifies, EX["team-payments"]))
    ok, text = co.conforms(data, shapes)
    assert not ok and "modifies must point at a Service, API or DataAsset" in text


# ---- O1: Application is a pack subclass of Service ---------------------------------------------------------------------
def test_application_is_not_a_core_concept_any_more():
    ids = [c["id"] for c in read("core/concepts.yml")["concepts"]]
    assert "Application" not in ids and len(ids) == 15 and "Application" not in co.CORE_CONCEPTS
    text = (ROOT / "core" / "relationships.yml").read_text(encoding="utf-8")
    assert all("Application" not in line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for hook in read("core/policy-hooks.yml")["hooks"]:
        assert "Application" not in (hook["applies_to"] if isinstance(hook["applies_to"], list) else [])


def test_the_application_pack_adds_application_as_a_subclass_of_service():
    [application] = read("packs/app/app-reference/concepts.yml")["concepts"]
    assert (application["id"], application["subclass_of"]) == ("Application", "Service")
    assert read("packs/app/app-reference/pack.yml")["requires_core"].startswith(">=0.3.0")


def test_an_application_meets_the_service_rules_through_its_subclass_triple(data, shapes):
    app = add_entity(data, EX["app-portal"], "Application", "f1", domain="architecture")
    data.add((app, USEP.exposes, EX["api-charges"]))
    data.add((EX["team-payments"], USEP.owns, app))
    data.parse(ROOT / "shapes" / "packs" / "app" / "app-reference.ttl", format="turtle")
    ok, text = co.conforms(data, shapes)
    assert ok, text
    data.remove((EX["team-payments"], USEP.owns, app))                 # the Service rule reaches the subclass
    ok, text = co.conforms(data, shapes)
    assert not ok and "exactly one owning Team" in text


def test_an_application_without_the_pack_triple_is_not_a_known_endpoint(data, shapes):
    app = add_entity(data, EX["app-portal"], "Application", "f1", domain="architecture")
    data.add((app, USEP.exposes, EX["api-charges"]))
    ok, text = co.conforms(data, shapes)
    assert not ok and "exposes must start at a Service" in text


# ---- O2: KPI is a pack subclass of Control ------------------------------------------------------------------------------
def test_the_organization_pack_adds_kpi_as_a_subclass_of_control(data, shapes):
    [kpi] = read("packs/org/org-reference/concepts.yml")["concepts"]
    assert (kpi["id"], kpi["subclass_of"]) == ("KPI", "Control") and "KPI" not in co.CORE_CONCEPTS
    node = add_entity(data, EX["kpi-auth"], "KPI", "f2", domain="security")
    data.add((EX["svc-checkout"], USEP.governed_by, node))
    data.parse(ROOT / "shapes" / "packs" / "org" / "org-reference.ttl", format="turtle")
    ok, text = co.conforms(data, shapes)
    assert ok, text


# ---- templates ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,version,depth", [("impact_of_change", "1.1", 3), ("policies_for", "1.0", 1), ("changes_touching", "1.0", 1)])
def test_flagship_template_versions_and_limits(name, version, depth):
    t = read(f"templates/{name}.yml")
    assert t["name"] == name and t["version"] == version
    assert t["limits"] == {"max_depth": depth, "fanout_cap": 200}


def test_all_templates_pass_the_checks_and_impact_of_change_names_modifies():
    rep = co.Report()
    co.check_templates(rep, co.check_core(co.Report()))
    assert rep.errors == []
    reach = read("templates/impact_of_change.yml")["steps"][0]["cypher"]
    assert "[:modifies|realizes|exposes|consumes|depends_on|deployed_to*1..3]" in reach
    assert "type(r) <> 'modifies' OR startNode(r) = a" in reach


# ---- mappings and the change-target table ------------------------------------------------------------------------------------
def test_the_pilot_mappings_declare_modifies_from_change_to_service():
    for source, source_object in (("git", "pull_request_file"), ("jira", "issue_component")):
        entries = read(f"packs/app/app-reference/mappings/{source}.yml")["mappings"]
        [entry] = [m for m in entries if m.get("relationship") == "modifies"]
        assert (entry["source_object"], entry["from_entity"], entry["to_entity"]) == (source_object, "Change", "Service")


RULE = {"id": "r1", "source_system": "git", "carrier_kind": "pull_request", "scope_field": "repository",
        "value_field": "changed_files[*]", "match": "prefix",
        "rows": [{"scope": "o/mono", "value": "services/a/", "target": {"key_type": "repository", "value": "o/a"}}]}


def targets_errors(tmp_path, *packs, level="app"):
    rep, core, seen = co.Report(), co.check_core(co.Report()), {}
    for i, rules in enumerate(packs):
        d = tmp_path / f"p{i}"
        d.mkdir()
        (d / "pack.yml").write_text(yaml.safe_dump({
            "id": f"{level}.p{i}", "level": co.LEVEL_NAME[level], "version": "0.1.0", "status": "draft", "signed": False,
            "owner_role": "x", "requires_core": ">=0.3.0", "additive_only": True}), encoding="utf-8")
        (d / "change-targets.yml").write_text(yaml.safe_dump({"change_targets": rules}), encoding="utf-8")
        co.check_pack(rep, level, d, core, seen)
    return rep.errors


def test_the_reference_change_targets_file_has_one_example_per_pilot_source():
    rules = read("packs/app/app-reference/change-targets.yml")["change_targets"]
    assert [(r["source_system"], r["carrier_kind"], r["match"]) for r in rules] == \
        [("git", "pull_request", "prefix"), ("jira", "issue", "exact")]
    assert all(len(r["rows"]) == 1 and r["rows"][0]["status"] == "placeholder" for r in rules)   # no real system is named


def test_a_clean_change_targets_file_passes(tmp_path):
    assert targets_errors(tmp_path, [RULE]) == []


@pytest.mark.parametrize("change,message", [
    ({"match": "fuzzy"}, "exact or prefix"), ({"guess": True}, "a rule has keys"), ({"scope_field": ""}, "scope_field is required"),
    ({"when": {"issue_type": "bug"}}, "when is a map"), ({"rows": [{"scope": "o/mono", "value": "x/"}]}, "a row needs"),
])
def test_a_wrong_change_targets_file_fails(tmp_path, change, message):
    assert any(message in e for e in targets_errors(tmp_path, [{**RULE, **change}]))


def test_change_targets_belong_to_an_application_pack(tmp_path):
    assert any("belongs to an application pack" in e for e in targets_errors(tmp_path, [RULE], level="org"))


def test_two_packs_at_one_level_cannot_map_the_same_path(tmp_path):
    errors = targets_errors(tmp_path, [RULE], [RULE])
    assert any("already mapped at the same level" in e and "CC-16" in e for e in errors)
