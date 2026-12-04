"""Regulatory scope stamping (OI-63, decision of 1 Dec 2026; S5-40): systems.yml `source_refs`, the organization pack's
`system-scopes.yml`, `systems_for` / `scope_of` in the bundle, and the pipeline stamping the scope on entity events.
All names and references are synthetic."""
import shutil
from pathlib import Path

import pytest
import yaml

from usep.core.clock import FakeClock
from usep.core.errors import ConfigError
from usep.core.models import SourceRecord
from usep.ontology import OntologyGate
from usep.ontology.bundle import OntologyBundle, source_ref_of
from usep.pipeline.domain import Pipeline
from usep.pipeline.events import entity_body

ROOT = Path(__file__).resolve().parents[2] / "ontology"
RETAIL = ["industry.retail-reference", "org.org-reference", "app.app-reference", "app.retail-app-reference"]
SYSTEMS = Path("packs") / "app" / "retail-app-reference" / "systems.yml"
ORG_SCOPES = Path("packs") / "org" / "org-reference" / "system-scopes.yml"


def load(root=ROOT, packs=RETAIL):
    return OntologyBundle.load(root, packs, allow_reference=True)


@pytest.fixture
def copy(tmp_path):
    dest = tmp_path / "ontology"
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "tests", "tools"))
    return dest


def edit(path: Path, change):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def system_row(data, sid):
    return next(r for r in data["systems"] if r["system_id"] == sid)


def add_pack(root: Path, level_folder: str, pack_id: str, level: str, **files):
    d = root / "packs" / level_folder / pack_id.split(".", 1)[1]
    d.mkdir(parents=True)
    manifest = {"id": pack_id, "level": level, "version": "0.1.0", "status": "draft", "signed": False, "owner_role": "x",
                "requires_core": ">=0.1.0 <1.0.0", "additive_only": True, "reference_only": True}
    (d / "pack.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    for name, content in files.items():
        (d / name).write_text(yaml.safe_dump(content, sort_keys=False), encoding="utf-8")
    return d


def rec(source_system, attributes, source_id="x-1"):
    return SourceRecord(tenant_id="tenant-local", source_system=source_system, source_id=source_id,
                        source_version="2026-11-17T10:00:00.000Z#000001", content_hash="a" * 64,
                        attributes=attributes, acl_ref="acl:repo-members", classification="internal",
                        extracted_at="2026-11-17T10:00:00.000Z")


# ---- bundle load ------------------------------------------------------------------------------------
def test_source_refs_load_from_the_retail_pack():
    bundle = load()
    loyalty = bundle.systems["loyalty-service"]
    assert ("git", "acme-retail/loyalty-service") in loyalty.source_refs and ("jira", "LOY") in loyalty.source_refs
    assert bundle.systems["checkout-service"].source_refs[:2] == (("git", "acme-retail/checkout-service"), ("git", "acme/demo"))
    assert bundle.systems["<system-key>"].source_refs == ()


def test_a_ref_for_a_source_system_the_system_does_not_list_fails_the_load(copy):
    edit(copy / SYSTEMS, lambda d: system_row(d, "payment-tokens-db")["source_refs"].append({"source_system": "jira", "ref": "PAY"}))
    with pytest.raises(ConfigError, match="unknown source system jira"):
        load(copy)


def test_a_ref_row_needs_both_keys_and_no_others(copy):
    edit(copy / SYSTEMS, lambda d: system_row(d, "pricing-service")["source_refs"].append({"source_system": "git"}))
    with pytest.raises(ConfigError, match="needs a source_system and a ref"):
        load(copy)
    edit(copy / SYSTEMS, lambda d: system_row(d, "pricing-service")["source_refs"].__setitem__(-1, {"source_system": "git", "ref": "a/b", "scope": "x"}))
    with pytest.raises(ConfigError, match="must be a mapping of source_system and ref"):
        load(copy)


def test_two_systems_claiming_one_ref_at_one_level_fail_the_load(copy):
    edit(copy / SYSTEMS, lambda d: system_row(d, "pricing-service")["source_refs"].append({"source_system": "jira", "ref": "loy"}))
    with pytest.raises(ConfigError, match="of system loyalty-service is also claimed by system pricing-service.*same level \\(CC-16\\)"):
        load(copy)                                                     # case does not make it another reference


def test_two_packs_at_one_level_claiming_one_ref_fail_the_load(copy):
    edit(copy / "packs" / "app" / "app-reference" / "systems.yml",
         lambda d: d["systems"][0].update(source_refs=[{"source_system": "git", "ref": "acme-retail/payment-tokens-db"}]))
    with pytest.raises(ConfigError, match="CC-16"):
        load(copy)


def test_a_more_specific_pack_wins_a_ref(copy):
    add_pack(copy, "project", "project.scope-test", "project", **{"systems.yml": {"systems": [
        {"system_id": "payments-squad-repo", "core_type": "Service", "source_systems": ["git"], "status": "sample",
         "regulatory_scope": ["pci_dss"], "source_refs": [{"source_system": "git", "ref": "acme-retail/loyalty-service"}]}]}})
    bundle = load(copy, RETAIL + ["project.scope-test"])
    assert [s.system_id for s in bundle.systems_for("git", "acme-retail/loyalty-service")] == ["payments-squad-repo"]
    assert ("git", "acme-retail/loyalty-service") not in bundle.systems["loyalty-service"].source_refs
    assert [s.system_id for s in bundle.systems_for("jira", "LOY")] == ["loyalty-service"]   # the rest stays


def test_the_organization_pack_adds_scopes(copy):
    edit(copy / ORG_SCOPES, lambda d: d.update(system_scopes=[
        {"system_id": "pricing-service", "add": ["gdpr_retail"]},
        {"system_id": "payment-tokens-db", "add": ["gdpr_retail", "pci_dss"], "note": "already pci; adds gdpr"}]))
    bundle = load(copy)
    assert bundle.systems["pricing-service"].regulatory_scope == ("gdpr_retail",)
    assert bundle.systems["payment-tokens-db"].regulatory_scope == ("gdpr_retail", "pci_dss")
    assert bundle.systems["loyalty-service"].regulatory_scope == ("gdpr_retail",)        # untouched


@pytest.mark.parametrize("row, message", [
    ({"system_id": "loyalty-service", "remove": ["gdpr_retail"]}, "never removes one"),
    ({"system_id": "loyalty-service", "regulatory_scope": []}, "never removes one"),
    ({"system_id": "loyalty-service", "add": []}, "non-empty list"),
    ({"system_id": "no-such-system", "add": ["pci_dss"]}, "not registered"),
    ({"system_id": "loyalty-service", "add": ["sox"]}, "which no pinned pack defines"),
])
def test_the_organization_pack_never_removes_and_fails_closed(copy, row, message):
    edit(copy / ORG_SCOPES, lambda d: d.update(system_scopes=[row]))
    with pytest.raises(ConfigError, match=message):
        load(copy)


def test_only_an_organization_pack_may_add_scopes(copy):
    add_pack(copy, "project", "project.scope-test", "project",
             **{"system-scopes.yml": {"system_scopes": [{"system_id": "loyalty-service", "add": ["pci_dss"]}]}})
    with pytest.raises(ConfigError, match="belongs to an organization pack"):
        load(copy, RETAIL + ["project.scope-test"])


# ---- matching per connector ---------------------------------------------------------------------------
@pytest.mark.parametrize("source_system, attributes, scope", [
    ("git", {"kind": "repository", "repository": "acme-retail/payment-tokens-db"}, ("pci_dss",)),
    ("git", {"kind": "adr", "repository": "Acme-Retail/Loyalty-Service", "path": "docs/adr/1.md"}, ("gdpr_retail",)),
    ("jira", {"kind": "issue", "key": "LOY-7", "project": "LOY"}, ("gdpr_retail",)),
    ("jira", {"kind": "issue_link", "project": "LOY", "from_key": "LOY-1", "to_key": "LOY-2"}, ("gdpr_retail",)),
    ("confluence", {"kind": "page", "id": "9", "space": "LOY"}, ("gdpr_retail",)),
    ("git", {"kind": "repository", "repository": "acme/demo"}, ()),                      # matches checkout: no scope
    ("jira", {"kind": "issue", "project": "ABC"}, ()),
    ("git", {"kind": "repository", "repository": "acme-retail/unknown"}, ()),           # no match
    ("jira", {"kind": "issue", "repository": "acme-retail/payment-tokens-db"}, ()),     # Jira matches on project only
    ("confluence", {"kind": "page", "space": "acme-retail/payment-tokens-db"}, ()),     # the source system must equal
    ("git", {"kind": "team", "handle": "@loyalty-squad"}, ()),                          # teams are shared: no reference
    ("servicenow", {"repository": "acme-retail/payment-tokens-db"}, ()),                # no ref rule for this source
])
def test_scope_of_matches_on_source_system_and_reference(source_system, attributes, scope):
    assert load().scope_of(rec(source_system, attributes)) == scope


def test_scope_of_is_the_sorted_union_of_the_matched_systems(copy):
    edit(copy / ORG_SCOPES, lambda d: d.update(system_scopes=[{"system_id": "customer-profile-db", "add": ["pci_dss"]}]))
    bundle = load(copy)
    assert bundle.scope_of(rec("git", {"repository": "acme-retail/customer-profile-db"})) == ("gdpr_retail", "pci_dss")
    assert bundle.systems_for("git", None) == () and bundle.systems_for("git", "  ") == ()
    assert source_ref_of(rec("jira", {"project": "  LOY "})) == "LOY"


# ---- pipeline stamping ------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pipeline():
    return Pipeline(FakeClock(), ontology=OntologyGate(load()))


def test_the_pipeline_stamps_a_matching_mapped_record(pipeline):
    record = rec("git", {"kind": "repository", "repository": "acme-retail/payment-tokens-db", "name": "payment-tokens-db"})
    event = pipeline.process([record]).events[0]
    assert event.entity_type == "Service"
    assert event.attributes["regulatory_scope"] == ["pci_dss"] and event.mapped_attributes["regulatory_scope"] == ["pci_dss"]
    body = entity_body(event, "entity.architecture", names="ontology")
    assert {"attribute": "regulatory_scope", "value": ["pci_dss"]} in body["changes"]
    assert body["schema_version"] == "1.0"                                                 # no contract change


def test_the_pipeline_stamps_a_record_that_is_not_mapped_to_a_concept(pipeline):
    record = rec("git", {"kind": "codeowners", "repository": "acme-retail/loyalty-service", "path": "CODEOWNERS", "rules": []})
    event = pipeline.process([record]).events[0]
    assert event.mapped_attributes is None and event.attributes["regulatory_scope"] == ["gdpr_retail"]


def test_no_match_means_no_scope_and_a_source_value_of_that_name_is_dropped(pipeline):
    plain = rec("git", {"kind": "repository", "repository": "acme-retail/unknown", "name": "unknown"})
    spoof = rec("git", {"kind": "repository", "repository": "acme/demo", "name": "demo", "regulatory_scope": ["pci_dss"]}, "x-2")
    events = pipeline.process([plain, spoof]).events
    assert [("regulatory_scope" in e.attributes, "regulatory_scope" in (e.mapped_attributes or {})) for e in events] == [(False, False)] * 2


def test_without_an_ontology_nothing_is_stamped():
    event = Pipeline(FakeClock()).process([rec("git", {"kind": "repository", "repository": "acme-retail/payment-tokens-db"})]).events[0]
    assert "regulatory_scope" not in event.attributes


def test_the_stamp_stays_inline_even_when_values_go_to_the_snapshot(pipeline):
    event = pipeline.process([rec("git", {"kind": "repository", "repository": "acme-retail/payment-tokens-db", "name": "p"})]).events[0]
    from dataclasses import replace
    body = entity_body(replace(event, evidence_ref="obj-1#0-10"), "entity.architecture", inline_limit=1)
    changes = {c["attribute"]: c for c in body["changes"]}
    assert changes["regulatory_scope"] == {"attribute": "regulatory_scope", "value": ["pci_dss"]}
    assert "value" not in changes["name"]
