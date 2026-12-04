import shutil
from pathlib import Path

import pytest
import yaml

from usep.core.errors import ConfigError
from usep.ontology.bundle import OntologyBundle, satisfies

ROOT = Path(__file__).resolve().parents[2] / "ontology"
PACKS = ["org.org-reference", "app.app-reference"]


def load(root=ROOT, packs=PACKS, **kw):
    kw.setdefault("allow_reference", True)
    return OntologyBundle.load(root, packs, **kw)


@pytest.fixture
def copy(tmp_path):
    """A writable copy of the ontology folder (without caches), for tests that edit definitions."""
    dest = tmp_path / "ontology"
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "tests", "tools"))
    return dest


def edit(path: Path, change):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


# ---- the real folder --------------------------------------------------------------------------
def test_the_real_core_and_packs_load_and_are_pinned():
    bundle = load()
    pins = bundle.pins
    assert pins.core_version == "0.3.0"
    assert [(p.id, p.level) for p in pins.packs] == [("org.org-reference", "organization"), ("app.app-reference", "application")]
    assert len(pins.digest) == 64
    # core 0.3.0: 15 core concepts, plus KPI (organization pack) and Application (application pack); 13 relationship types
    assert len(bundle.concepts) == 17 and len(bundle.relationships) == 13
    assert "modifies" in bundle.relationships
    assert pins.as_dict()["packs"][1] == {"id": "app.app-reference", "level": "application", "version": "0.1.0"}


def test_the_digest_is_stable_and_covers_the_pinned_packs():
    assert load().pins.digest == load().pins.digest
    assert load(packs=[]).pins.digest != load().pins.digest            # a pack changes what is pinned
    assert load(packs=PACKS[::-1]).pins.digest == load().pins.digest   # order of the list does not matter


def test_any_edit_to_a_definition_changes_the_digest(copy):
    before = load(copy).pins.digest
    edit(copy / "core" / "vocabularies.yml", lambda d: d["lifecycle_state"]["values"].append("parked"))
    assert load(copy).pins.digest != before


def test_line_endings_do_not_change_the_digest(copy):
    before = load(copy).pins.digest
    for path in (copy / "core").glob("*.yml"):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert load(copy).pins.digest == before


def test_a_subclass_inherits_its_parents_attributes():
    bundle = load(packs=["industry.banking-reference"])
    scheme = bundle.concepts["PaymentScheme"]
    assert scheme.parent == "Policy" and scheme.attributes["name"].required and "scheme_name" in scheme.attributes
    assert "Service" in bundle.concepts and bundle.concepts["Decision"].attributes["status"].values_ref == "decision_status"


def test_retail_is_the_first_industry_pack_and_owns_pci_dss():
    bundle = load(packs=["industry.retail-reference"])
    assert {"pci_dss", "gdpr_retail", "food_safety", "age_restricted_goods"} <= bundle.vocabularies["regulatory_scope"]
    assert bundle.vocabularies["retail_channel"] == frozenset({"in_store", "online", "mobile_app", "marketplace", "wholesale"})
    channel = bundle.concepts["MerchandisingPolicy"].attributes["channel"]
    assert channel.values_ref == "retail_channel" and bundle.concepts["LoyaltyScheme"].parent == "Policy"


def test_both_industry_reference_packs_can_be_pinned_together():
    bundle = load(packs=["industry.banking-reference", "industry.retail-reference"])   # no same-level clash (OI-62)
    assert {"PaymentScheme", "MerchandisingPolicy"} <= set(bundle.concepts)


def test_a_vocabulary_a_pack_adds_may_not_repeat_a_core_vocabulary(copy):
    path = copy / "packs" / "industry" / "retail-reference" / "vocabularies.yml"
    edit(path, lambda d: d["terms"].append({"id": "criticality", "values": ["x"]}))
    with pytest.raises(ConfigError, match="redefines vocabulary"):
        load(copy, packs=["industry.retail-reference"])


def test_registered_systems_are_loaded_with_their_core_type_and_scope():
    # Application is defined by app.app-reference since core 0.3.0 (OI-106), so the retail pack is pinned with it
    bundle = load(packs=["industry.retail-reference", "app.app-reference", "app.retail-app-reference"])
    assert bundle.systems["checkout-service"].core_type == "Service"
    assert bundle.systems["payment-tokens-db"].regulatory_scope == ("pci_dss",)
    assert bundle.systems["supplier-portal"].core_type == "Application"


def test_application_is_a_pack_subclass_of_service_and_kpi_of_control():
    core_only = load(packs=[])
    assert "Application" not in core_only.concepts and "KPI" not in core_only.concepts and len(core_only.concepts) == 15
    bundle = load()
    application, kpi = bundle.concepts["Application"], bundle.concepts["KPI"]
    assert application.parent == "Service" and set(application.attributes) == set(bundle.concepts["Service"].attributes)
    assert kpi.parent == "Control" and set(kpi.attributes) == set(bundle.concepts["Control"].attributes)


def test_a_system_typed_application_needs_the_pack_that_defines_it():
    with pytest.raises(ConfigError, match="unknown concept Application"):
        load(packs=["industry.retail-reference", "app.retail-app-reference"])


def test_a_system_scope_needs_a_pinned_pack_that_defines_it():
    with pytest.raises(ConfigError, match="which no pinned pack defines"):
        load(packs=["app.retail-app-reference"])          # retail industry pack not pinned: gdpr_retail is unknown


def test_a_system_must_map_to_a_known_concept_and_be_registered_once(copy):
    path = copy / "packs" / "app" / "retail-app-reference" / "systems.yml"
    edit(path, lambda d: d["systems"][0].update(core_type="Spaceship"))
    with pytest.raises(ConfigError, match="unknown concept"):
        load(copy, packs=["industry.retail-reference", "app.retail-app-reference"])
    edit(path, lambda d: d["systems"][0].update(core_type="Service", system_id="catalog-service"))
    with pytest.raises(ConfigError, match="registered twice"):
        load(copy, packs=["industry.retail-reference", "app.retail-app-reference"])


# ---- refusals: the loader fails closed ----------------------------------------------------------
def test_a_reference_only_pack_is_refused_unless_allowed():
    with pytest.raises(ConfigError, match="reference_only"):
        load(allow_reference=False)


def test_unsigned_packs_are_refused_when_signatures_are_required():
    with pytest.raises(ConfigError, match="not signed"):
        load(require_signed=True)


def test_an_unknown_or_repeated_pack_is_refused():
    with pytest.raises(ConfigError, match="not found"):
        load(packs=["org.no-such-pack"])
    with pytest.raises(ConfigError, match="twice"):
        load(packs=["org.org-reference", "org.org-reference"])


def test_a_pack_that_needs_a_newer_core_is_refused(copy):
    edit(copy / "packs" / "org" / "org-reference" / "pack.yml", lambda d: d.update(requires_core=">=1.0.0"))
    with pytest.raises(ConfigError, match="needs core"):
        load(copy)


def test_two_packs_at_one_level_may_not_define_the_same_concept(copy):
    twin = copy / "packs" / "industry" / "twin"
    shutil.copytree(copy / "packs" / "industry" / "banking-reference", twin)
    edit(twin / "pack.yml", lambda d: d.update(id="industry.twin"))
    with pytest.raises(ConfigError, match="CC-16"):
        load(copy, packs=["industry.banking-reference", "industry.twin"])


def test_a_mapping_to_an_unknown_concept_or_attribute_is_refused(copy):
    path = copy / "packs" / "app" / "app-reference" / "mappings" / "git.yml"
    edit(path, lambda d: d["mappings"][0].update(entity="Spaceship"))
    with pytest.raises(ConfigError, match="unknown concept"):
        load(copy)
    edit(path, lambda d: d["mappings"][0].update(entity="Service", fields={"colour": "name"}))
    with pytest.raises(ConfigError, match="not an attribute of Service"):
        load(copy)


def test_no_core_means_an_error(tmp_path):
    with pytest.raises(ConfigError, match="no core ontology"):
        OntologyBundle.load(tmp_path, [])


# ---- version ranges -------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "version,spec,ok",
    [("0.1.0", ">=0.1.0 <1.0.0", True), ("0.0.9", ">=0.1.0 <1.0.0", False), ("1.0.0", ">=0.1.0 <1.0.0", False),
     ("1.2.3", "==1.2.3", True), ("1.2.3", ">1.2.3", False), ("2.0.0", ">=1.0.0", True)],
)
def test_version_ranges(version, spec, ok):
    assert satisfies(version, spec) is ok


def test_a_malformed_range_or_version_is_an_error():
    with pytest.raises(ConfigError):
        satisfies("0.1.0", "~0.1")
    with pytest.raises(ConfigError):
        satisfies("v1", ">=0.1.0")


# ---- review of 30 Nov 2026: same-level conflicts and policies at load (fail closed) ------------------
def _second_app_pack(root, mappings):
    d = root / "packs" / "app" / "app-two"
    (d / "mappings").mkdir(parents=True)
    mf = yaml.safe_load((root / "packs/app/app-reference/pack.yml").read_text())
    mf.update(id="app.app-two", files={"mappings": ["mappings/jira.yml"]})
    (d / "pack.yml").write_text(yaml.safe_dump(mf))
    (d / "mappings" / "jira.yml").write_text(yaml.safe_dump(mappings))


JIRA_BUG = {"source_system": "jira", "on_unmapped": "evidence", "mappings": [
    {"source_object": "issue", "when": {"issue_type": ["epic", "story"]}, "entity": "Requirement"}]}


def test_two_packs_at_one_level_cannot_map_the_same_source_object_or_set_on_unmapped(copy):
    _second_app_pack(copy, JIRA_BUG)
    with pytest.raises(ConfigError, match="same level"):
        load(copy, PACKS + ["app.app-two"])


def test_a_more_specific_level_wins_on_unmapped_and_mappings(copy):
    prj = copy / "packs" / "project" / "project-reference"
    (prj / "mappings").mkdir(exist_ok=True)
    (prj / "mappings" / "jira.yml").write_text(yaml.safe_dump({"source_system": "jira", "on_unmapped": "evidence", "mappings": [
        {"source_object": "issue", "when": {"issue_type": ["epic", "story"]}, "entity": "Change"}]}))
    mf = yaml.safe_load((prj / "pack.yml").read_text())
    mf.setdefault("files", {})["mappings"] = ["mappings/jira.yml"]
    (prj / "pack.yml").write_text(yaml.safe_dump(mf))
    b = load(copy, PACKS + ["project.project-reference"])
    assert b.mappings["jira"].on_unmapped == "evidence"                        # the app pack says quarantine; project is more specific
    first = next(e for e in b.mappings["jira"].entries if e.source_object == "issue" and e.when.get("issue_type") == ("epic", "story"))
    assert first.entity == "Change" and first.pack_level == "project"


def test_the_core_cannot_allow_and_a_pack_cannot_loosen_policies_at_load(copy):
    core = copy / "core" / "policies.yml"
    core.write_text(core.read_text().replace("effect: restrict_to_owners", "effect: allow", 1))
    with pytest.raises(ConfigError, match="no layer may allow"):
        load(copy)


def test_a_pack_policy_that_lowers_an_approval_fails_the_load(copy):
    (copy / "packs/org/org-reference/policies.yml").write_text(yaml.safe_dump({"policies": [
        {"id": "org.t3", "effect": "require_approval", "when": {"action_list": "tier3"}, "approvals": {"approvers": 1}}]}))
    with pytest.raises(ConfigError, match="only tighten"):
        load(copy)
