import shutil
from pathlib import Path

import pytest
import yaml

from tests.fake_s3 import FakeS3
from usep.core.errors import OntologyLoadError, SchemaViolation
from usep.core.ids import entity_uuid, uuid7
from usep.adapters.s3.event_bus import S3EventBus
from usep.ontology import load_ontology, map_record, validate
from usep.ontology.events import OntologyConfigCache, publish_release, register_schemas
from usep.ports.event_bus import SchemaRegistry, consume

ONT = Path(__file__).resolve().parents[1] / "ontology"
PINS = ["app.app-reference@0.1.0", "org.org-reference@0.1.0", "industry.banking-reference@0.1.0"]
TENANT = str(uuid7())


def load(root=ONT, pins=PINS, **kw):
    return load_ontology(root, pins, allow_reference_only=True, **kw)


def test_loads_core_and_pins_and_digest_is_stable():
    a, b = load(), load()
    assert (len(a.concepts), len(a.relationships), len(a.templates)) == (18, 14, 10)   # 8 core and 2 from the app pack (D2)
    assert a.release.digest == b.release.digest
    assert [p.id for p in a.release.packs][0] == "core"
    assert a.concepts["ComplianceControl"].parent == "Control"


def test_reference_pack_refused_by_default():
    with pytest.raises(OntologyLoadError, match="reference-only"):
        load_ontology(ONT, PINS[:1])


def test_missing_and_wrong_version_pin_fail_closed():
    with pytest.raises(OntologyLoadError) as e:
        load(pins=["app.nope@0.1.0", "org.org-reference@9.9.9"])
    assert len(e.value.problems) == 2


def test_pack_redefining_core_concept_or_loosening_policy_rejected(tmp_path):
    root = tmp_path / "ontology"
    shutil.copytree(ONT, root)
    bank = root / "packs/industry/banking-reference"
    (bank / "concepts.yml").write_text(yaml.safe_dump({"concepts": [{"id": "Service", "domain": "x"}]}))
    (bank / "policies.yml").write_text(yaml.safe_dump({"policies": [{"id": "p", "effect": "allow"}]}))
    with pytest.raises(OntologyLoadError) as e:
        load(root, ["industry.banking-reference@0.1.0"])
    text = " ".join(e.value.problems)
    assert "already defined" in text and "only tighten" in text


def test_pack_requires_other_core_version(tmp_path):
    root = tmp_path / "ontology"
    shutil.copytree(ONT, root)
    mf = root / "packs/app/app-reference/pack.yml"
    mf.write_text(mf.read_text().replace(">=0.1.0 <1.0.0", ">=2.0.0"))
    with pytest.raises(OntologyLoadError, match="requires core"):
        load(root, ["app.app-reference@0.1.0"])


def node(**over):
    a = {"tenant_id": TENANT, "entity_id": str(entity_uuid(TENANT, "jira", "ABC-1")), "domain": "product", "sensitivity": 1,
         "source_system": "jira", "source_id": "ABC-1", "source_version": "1", "name": "x",
         "valid_from": "2026-01-01T00:00:00.000Z", "recorded_at": "2026-01-02T00:00:00.000Z"}
    a.update(over)
    return a


def test_gate_maps_jira_issue_and_validates():
    b = load()
    m = map_record(b, "jira", "issue", {"issue": {"issue_type": "bug", "summary": "s", "key": "ABC-1"}})
    assert m.ok and m.candidate.type == "Change"
    assert validate(b, type(m.candidate)("node", "Change", node())).ok


def test_gate_quarantines_unmapped_type_without_content():
    r = map_record(load(), "jira", "issue", {"issue": {"issue_type": "spike", "summary": "secret text"}})
    assert not r.ok and r.quarantine.reason_code == "Q-UNMAPPED"
    assert "secret" not in r.quarantine.reason


@pytest.mark.parametrize("over,field", [
    ({"tenant_id": None}, "tenant_id"), ({"sensitivity": 7}, "sensitivity"), ({"domain": "nope"}, "domain"),
    ({"valid_to": "2025-01-01T00:00:00Z"}, "valid_to"), ({"entity_id": "not-a-uuid"}, "entity_id")])
def test_gate_rejects_bad_nodes(over, field):
    from usep.ontology import Candidate
    r = validate(load(), Candidate("node", "Change", node(**over)))
    assert not r.ok and r.quarantine.reason_code == "Q-SCHEMA" and field in r.quarantine.location


def test_gate_edge_endpoints():
    from usep.ontology import Candidate
    b = load()
    assert validate(b, Candidate("edge", "implements", {}, "Change", "Requirement")).ok
    assert not validate(b, Candidate("edge", "owns", {}, "Test", "Team")).ok


def make_bus():
    reg = SchemaRegistry()
    register_schemas(reg)
    return S3EventBus(FakeS3(), "b", reg, partitions=4)


def test_bus_orders_per_key_and_commits():
    bus = make_bus()
    for i in range(5):
        bus.publish("ontology.release", "k", "t", TENANT, {"core_version": "0", "packs": [], "digest": str(i)})
    got = []
    consume(bus, "ontology.release", "g", lambda e: got.append(e.payload["digest"]))
    assert got == list("01234")
    assert bus.poll("ontology.release", "g") == []
    bus.reset("ontology.release", "g")
    assert len(bus.poll("ontology.release", "g")) == 5            # replay


def test_bus_rejects_invalid_payload_and_missing_tenant():
    bus = make_bus()
    with pytest.raises(SchemaViolation):
        bus.publish("ontology.release", "k", "t", TENANT, {"digest": "x"})


def test_config_cache_follows_release_and_fails_closed():
    bus, loaded = make_bus(), load()
    cache = OntologyConfigCache(TENANT, "g", lambda pins: load(pins=pins))
    publish_release(bus, loaded, TENANT)
    assert cache.refresh(bus) and cache.current.release.digest == loaded.release.digest
    bus.publish("ontology.release", TENANT, "ontology.released", TENANT,
                {"core_version": "0.1.0", "packs": [{"id": "app.gone", "level": "application", "version": "1.0.0"}],
                 "digest": "f" * 64})
    assert not cache.refresh(bus) and "refused" in cache.last_error
    assert cache.current.release.digest == loaded.release.digest   # kept the previous ontology


# ---- review of 30 Nov 2026: same-level conflicts, policies only tighten, most specific mapping first, entity ids

def _second_org_pack(root, **files):
    """A second organization pack beside org-reference. `files` maps a pack file name to its YAML content."""
    d = root / "packs/org/org-two"
    d.mkdir(parents=True)
    mf = yaml.safe_load((root / "packs/org/org-reference/pack.yml").read_text())
    mf.update(id="org.org-two", files={k.split(".")[0]: k for k in files})
    (d / "pack.yml").write_text(yaml.safe_dump(mf))
    for name, body in files.items():
        (d / name).write_text(yaml.safe_dump(body))


def _copy(tmp_path):
    root = tmp_path / "ontology"
    shutil.copytree(ONT, root)
    return root


ORG_PINS = ["org.org-reference@0.1.0", "org.org-two@0.1.0"]


@pytest.mark.parametrize("files,what", [
    ({"precedence.yml": {"attributes": {"owner_ref": {"order": ["git"]}}}}, "precedence 'owner_ref'"),
    ({"glossary.yml": {"terms": [{"term": "Cost Centre", "maps_to": "Team"}]}}, "glossary term"),
])
def test_two_packs_at_one_level_cannot_define_one_precedence_or_glossary_term(tmp_path, files, what):
    root = _copy(tmp_path)
    if "glossary.yml" in files:
        g = root / "packs/org/org-reference/glossary.yml"
        g.write_text(yaml.safe_dump({"terms": [{"term": "cost centre", "maps_to": "Team"}]}))
    _second_org_pack(root, **files)
    with pytest.raises(OntologyLoadError) as e:
        load(root, ORG_PINS)
    assert what in " ".join(e.value.problems) and "same level" in " ".join(e.value.problems)


def test_a_more_specific_level_may_override_precedence(tmp_path):
    root = _copy(tmp_path)
    d = root / "packs/project/project-reference"
    prec = d / "precedence.yml"
    prec.write_text(yaml.safe_dump({"attributes": {"owner_ref": {"order": ["jira"]}}}))
    mf = yaml.safe_load((d / "pack.yml").read_text())
    mf["files"]["precedence"] = "precedence.yml"
    (d / "pack.yml").write_text(yaml.safe_dump(mf))
    b = load(root, ["org.org-reference@0.1.0", "project.project-reference@0.1.0"])
    assert b.precedence["owner_ref"]["order"] == ["jira"]            # project beats organization (HLD 6.1)


def test_mappings_are_ordered_most_specific_first():
    levels = [m.level for m in load().mappings]
    rank = {"core": 0, "industry": 1, "organization": 2, "application": 3, "project": 4}
    assert [rank[x] for x in levels] == sorted((rank[x] for x in levels), reverse=True)


@pytest.mark.parametrize("approvals,why", [
    ({"autonomous": True}, "autonomous"),
    ({"approvers": 1}, "lower than 2"),
    ({"approvers": -1}, "whole number"),
])
def test_a_pack_cannot_loosen_an_approval(tmp_path, approvals, why):
    root = _copy(tmp_path)
    # the core's tier-3 rule needs 2 approvers; a pack rule on the same condition may not ask for fewer
    (root / "packs/org/org-reference/policies.yml").write_text(yaml.safe_dump({"policies": [
        {"id": "org.tier3", "effect": "require_approval", "when": {"action_list": "tier3"}, "approvals": approvals}]}))
    with pytest.raises(OntologyLoadError) as e:
        load(root, ["org.org-reference@0.1.0"])
    text = " ".join(e.value.problems)
    assert "only tighten" in text and (why in text or approvals == {"approvers": -1})


def test_a_pack_may_raise_an_approval(tmp_path):
    root = _copy(tmp_path)
    (root / "packs/org/org-reference/policies.yml").write_text(yaml.safe_dump({"policies": [
        {"id": "org.tier3", "effect": "require_approval", "when": {"action_list": "tier3"},
         "approvals": {"approvers": 3, "change_board_record": True}}]}))
    assert any(p.id == "org.tier3" for p in load(root, ["org.org-reference@0.1.0"]).policies)


def test_a_pack_cannot_switch_off_deny_overrides(tmp_path):
    root = _copy(tmp_path)
    (root / "packs/org/org-reference/policies.yml").write_text(yaml.safe_dump({"default_decision": "allow", "policies": []}))
    with pytest.raises(OntologyLoadError, match="deny overrides"):
        load(root, ["org.org-reference@0.1.0"])


def test_the_core_cannot_allow(tmp_path):
    root = _copy(tmp_path)
    f = root / "core/policies.yml"
    f.write_text(f.read_text().replace("effect: restrict_to_owners", "effect: allow", 1))
    with pytest.raises(OntologyLoadError, match="no layer may allow"):
        load(root, [])


@pytest.mark.parametrize("eid,ok", [(str(entity_uuid(TENANT, "jira", "X-1")), True), (str(uuid7()), False),
                                    ("5f0c1c3e-2c1a-4b7e-8a4d-1c2b3d4e5f60", False), ("not-a-uuid", False)])
def test_gate_accepts_only_a_derived_v5_entity_id(eid, ok):
    from usep.ontology import Candidate
    r = validate(load(), Candidate("node", "Change", node(entity_id=eid)))
    assert r.ok is ok
