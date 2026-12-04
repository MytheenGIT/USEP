from pathlib import Path

import pytest

from usep.core.clock import FakeClock
from usep.core.models import Q_SCHEMA, SourceRecord
from usep.ontology.bundle import OntologyBundle
from usep.ontology.gate import CARRIER, EVIDENCE, MAPPED, REJECTED, RELATIONSHIP, UNMODELLED, OntologyGate
from usep.pipeline.domain import Pipeline

ROOT = Path(__file__).resolve().parents[2] / "ontology"


@pytest.fixture(scope="module")
def bundle():
    return OntologyBundle.load(ROOT, ["org.org-reference", "app.app-reference", "project.project-reference"], allow_reference=True)


@pytest.fixture
def gate(bundle):
    return OntologyGate(bundle)


def record(attributes, source_system="git", entity_type="") -> SourceRecord:
    return SourceRecord(
        tenant_id="t1", source_system=source_system, source_id="s1",
        source_version="2026-01-01T00:00:00.000Z#000001", content_hash="h", attributes=attributes,
        acl_ref="acl:x", classification="internal", extracted_at="2026-01-01T00:00:00.000Z",
        size_bytes=10, entity_type=entity_type,
    )


# ---- git: what each record kind becomes --------------------------------------------------------------
def test_a_repository_is_a_service(gate):
    out = gate.check(record({"kind": "repository", "repository": "o/r", "name": "r"}))
    assert (out.status, out.concept, out.ok) == (MAPPED, "Service", True)


def test_a_service_without_a_name_is_rejected(gate):
    out = gate.check(record({"kind": "repository", "repository": "o/r"}))
    assert out.status == REJECTED and out.concept == "Service" and out.detail == "missing required attribute: name"


def test_team_and_schema_become_concepts(gate):
    assert gate.check(record({"kind": "team", "handle": "@a", "name": "a"})).concept == "Team"
    assert gate.check(record({"kind": "schema", "path": "db/schema.sql", "tables": ["t"]})).concept == "DataAsset"


def test_an_adr_status_is_checked_against_the_core_vocabulary(gate):
    assert gate.check(record({"kind": "adr", "title": "Use X", "status": "Accepted"})).status == MAPPED   # case-insensitive
    assert gate.check(record({"kind": "adr", "title": "Use X"})).status == MAPPED                         # status is optional
    out = gate.check(record({"kind": "adr", "title": "Use X", "status": "Whatever"}))
    assert out.status == REJECTED and out.detail == "value not allowed for status"
    assert "Whatever" not in out.detail                                   # a quarantine row never carries content


def test_an_adr_without_a_title_is_rejected(gate):
    assert gate.check(record({"kind": "adr", "status": "accepted"})).detail == "missing required attribute: name"


def test_carriers_and_unmodelled_kinds_pass_without_a_concept(gate):
    assert gate.check(record({"kind": "codeowners", "rules": []})).status == CARRIER
    assert gate.check(record({"kind": "manifest", "dependencies": []})).status == CARRIER
    assert gate.check(record({"kind": "package", "name": "x"})).status == UNMODELLED


def test_an_unlisted_git_file_is_evidence_not_a_rejection(gate):
    assert gate.check(record({"kind": "readme"})).status == EVIDENCE
    assert gate.check(record({"name": "no kind at all"})).status == EVIDENCE


def test_the_kind_falls_back_to_entity_type(gate):
    assert gate.check(record({"name": "r"}, entity_type="repository")).concept == "Service"


# ---- jira: every type matters, so an unknown one is quarantined -------------------------------------------
def test_a_mapped_jira_issue_type_passes_and_its_state_is_translated(gate):
    rec = record({"issue_type": "bug", "summary": "x", "status": "In Review"}, "jira", "issue")
    out = gate.check(rec)
    assert (out.status, out.concept) == (MAPPED, "Change")
    assert gate.mapped_attributes(rec, out)["change_state"] == "in_review"           # the project pack's table, HLD 6 Table 10
    rec = record({"issue_type": "story", "summary": "x", "status": "Open"}, "jira", "issue")
    out = gate.check(rec)
    assert out.concept == "Requirement" and gate.mapped_attributes(rec, out)["status"] == "draft"


def test_an_unmapped_jira_issue_type_is_rejected(gate):
    out = gate.check(record({"issue_type": "spike", "summary": "x"}, "jira", "issue"))
    assert out.status == REJECTED and out.detail.startswith("unmapped type: jira/issue")


def test_an_unknown_source_system_is_rejected(gate):
    out = gate.check(record({"kind": "repository", "name": "r"}, "mystery"))
    assert out.status == REJECTED and "no mapping for source system mystery" in out.detail


def test_relationship_entries_pass(bundle):
    # a source object the pack maps to a relationship is not an entity; the edge rules build the edge
    out = OntologyGate(bundle).check(record({"kind": "codeowners_entry"}))
    assert out.status == RELATIONSHIP


def test_stats_count_each_path(gate):
    gate.check(record({"kind": "repository", "name": "r"}))
    gate.check(record({"kind": "repository"}))
    gate.check(record({"kind": "readme"}))
    assert dict(gate.stats) == {MAPPED: 1, REJECTED: 1, EVIDENCE: 1}


# ---- in the pipeline ---------------------------------------------------------------------------------------
def test_the_pipeline_quarantines_a_rejected_record_and_keeps_the_rest(bundle):
    pipe = Pipeline(FakeClock(), ontology=OntologyGate(bundle))
    good = record({"kind": "repository", "repository": "o/r", "name": "r"})
    bad = record({"kind": "adr", "title": "t", "status": "Whatever"})
    out = pipe.process([good, bad])
    assert len(out.events) == 1 and out.events[0].attributes["name"] == "r"
    assert [(q.reason, q.detail) for q in out.quarantined] == [(Q_SCHEMA, "value not allowed for status")]


def test_without_a_gate_the_pipeline_is_unchanged():
    out = Pipeline(FakeClock()).process([record({"kind": "adr", "title": "t", "status": "Whatever"})])
    assert len(out.events) == 1 and out.quarantined == []


def test_an_unmapped_type_is_quarantined_as_q_unmapped_not_q_schema(gate):
    from usep.core.models import Q_UNMAPPED
    out = gate.check(record(source_system="jira", attributes={"kind": "issue", "issuetype": "Mystery"}))
    assert out.status == REJECTED and out.code == Q_UNMAPPED


# ---- mapping conditions (architect decision 1 Dec 2026, OI-131) --------------------------------------
def test_a_list_value_matches_when_any_value_is_allowed_and_an_empty_condition_means_no_value(gate):
    page = record({"label": ["meeting-notes", "adr"], "title": "t"}, "confluence", "page")
    assert gate.check(page).concept == "Decision"                           # several labels: any allowed one matches
    none = record({"label": [], "title": "t"}, "confluence", "page")
    assert gate.check(none).status == EVIDENCE                              # the `label: []` rule: a page with no label
    other = record({"label": ["meeting-notes"], "title": "t"}, "confluence", "page")
    assert gate.check(other).status == EVIDENCE                             # no rule matches: on_unmapped is evidence


def test_a_decision_page_with_properties_maps_and_a_bad_status_is_checked_by_the_gate(gate):
    ok = gate.check(record({"label": ["adr"], "title": "t", "decision_status": "accepted", "decided_on": "2026-11-30"},
                           "confluence", "page"))
    assert (ok.status, ok.concept) == (MAPPED, "Decision")
    no_props = gate.check(record({"label": ["adr"], "title": "t"}, "confluence", "page"))
    assert no_props.status == MAPPED                                        # status and date stay optional
    bad = gate.check(record({"label": ["adr"], "title": "t", "decision_status": "maybe"}, "confluence", "page"))
    assert bad.status == REJECTED                                           # the connector never sends this; the gate would refuse it
