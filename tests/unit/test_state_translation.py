"""The project pack's state translation (HLD 6 Table 10): a source state becomes a core value, or the record is quarantined as Q-STATE."""
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from usep.core.clock import FakeClock
from usep.core.errors import ConfigError
from usep.core.models import Q_STATE, SourceRecord
from usep.ontology.bundle import OntologyBundle
from usep.ontology.gate import MAPPED, REJECTED, OntologyGate
from usep.pipeline.domain import Pipeline

ROOT = Path(__file__).resolve().parents[2] / "ontology"
PACKS = ["org.org-reference", "app.app-reference", "project.project-reference"]


def load(root=ROOT, packs=PACKS):
    return OntologyBundle.load(root, packs, allow_reference=True)


def rec(system="jira", kind="issue", **attrs) -> SourceRecord:
    return SourceRecord(tenant_id="t1", source_system=system, source_id="K-1", source_version="2026-01-01T00:00:00.000Z#000001",
                        content_hash="h", attributes={"kind": kind, **attrs}, acl_ref="acl:x", classification="internal",
                        extracted_at="2026-01-01T00:00:00.000Z", size_bytes=10, entity_type=kind)


@pytest.fixture
def copy(tmp_path):
    dest = tmp_path / "ontology"
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns("__pycache__", "tests", "tools"))
    return dest


def edit_workflow(root, change):
    p = root / "packs/project/project-reference/workflow.yml"
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    change(data)
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize("attrs,attribute,expected", [
    ({"issue_type": "bug", "summary": "x", "status": "In Progress"}, "change_state", "in_progress"),
    ({"issue_type": "bug", "summary": "x", "status": "in progress"}, "change_state", "in_progress"),    # case does not matter
    ({"issue_type": "story", "summary": "x", "status": "Done"}, "status", "implemented"),
    ({"issue_type": "incident", "summary": "x", "status": "In Progress", "priority": "Highest"}, "status", "mitigated"),
    ({"issue_type": "incident", "summary": "x", "status": "Done", "priority": "Highest"}, "severity", "sev1"),
])
def test_the_event_carries_the_core_value(attrs, attribute, expected):
    gate = OntologyGate(load())
    r = rec(**attrs)
    out = gate.check(r)
    assert out.status == MAPPED and gate.mapped_attributes(r, out)[attribute] == expected


def test_a_state_with_no_rule_is_quarantined_as_q_state_and_names_no_value():
    gate = OntologyGate(load())
    out = gate.check(rec(issue_type="bug", summary="x", status="Waiting on vendor"))
    assert out.status == REJECTED and out.code == Q_STATE and "Waiting on vendor" not in out.detail
    assert "change_state" in out.detail


def test_the_same_word_means_different_things_per_concept():
    gate = OntologyGate(load())
    story = gate.check(rec(issue_type="story", summary="x", status="Approved"))                    # a Requirement: approved
    incident = gate.check(rec(issue_type="incident", summary="x", status="Approved", priority="High"))   # an Incident has no such state
    assert story.status == MAPPED and incident.code == Q_STATE


def test_without_a_project_pack_a_translated_field_fails_closed():
    gate = OntologyGate(load(packs=["org.org-reference", "app.app-reference"]))
    out = gate.check(rec(issue_type="bug", summary="x", status="In Progress"))
    assert out.status == REJECTED and out.code == Q_STATE


def test_a_pull_request_state_uses_the_git_rows():
    gate = OntologyGate(load())
    r = rec(system="git", kind="pull_request", title="t", state="merged", id="1")
    out = gate.check(r)
    assert out.status == MAPPED and gate.mapped_attributes(r, out)["change_state"] == "approved"


def test_the_pipeline_quarantines_q_state_and_sends_the_translated_value():
    pipe = Pipeline(FakeClock(), ontology=OntologyGate(load()))
    ok = rec(issue_type="bug", summary="x", status="In Review")
    bad = replace(ok, source_id="K-2", attributes={**ok.attributes, "status": "???"})
    out = pipe.process([ok, bad])
    assert out.events[0].mapped_attributes["change_state"] == "in_review"
    assert [q.reason for q in out.quarantined] == [Q_STATE] and "???" not in out.quarantined[0].detail


# ---- the load is fail closed ------------------------------------------------------------------------
def test_a_value_outside_the_vocabulary_fails_the_load(copy):
    edit_workflow(copy, lambda d: d["issue_workflow"].append({"source_state": "Flying", "change_state": "flying"}))
    with pytest.raises(ConfigError, match="not a value of change_state"):
        load(copy)


def test_a_row_for_an_attribute_that_is_not_enumerated_fails_the_load(copy):
    edit_workflow(copy, lambda d: d["issue_workflow"].append({"source_state": "X", "name": "y"}))
    with pytest.raises(ConfigError, match="no enumerated attribute name"):
        load(copy)


def test_two_packs_at_one_level_cannot_translate_the_same_state(copy):
    d = copy / "packs/project/project-two"
    d.mkdir(parents=True)
    mf = yaml.safe_load((copy / "packs/project/project-reference/pack.yml").read_text())
    mf.update(id="project.project-two")
    (d / "pack.yml").write_text(yaml.safe_dump(mf))
    (d / "workflow.yml").write_text(yaml.safe_dump({"source_system": "jira", "issue_workflow": [
        {"source_state": "To Do", "change_state": "approved"}]}))
    with pytest.raises(ConfigError, match="same level"):
        load(copy, PACKS + ["project.project-two"])


def test_a_more_specific_pack_overrides_a_less_specific_state_rule(copy):
    d = copy / "packs/project/project-reference"
    # the org pack (less specific) maps "To Do" to approved; the project pack still wins with its own "proposed"
    org = copy / "packs/org/org-reference"
    (org / "workflow.yml").write_text(yaml.safe_dump({"source_system": "jira", "issue_workflow": [
        {"source_state": "To Do", "change_state": "approved"}]}))
    b = load(copy)
    assert b.translate("jira", "change_state", "To Do", None) == "proposed"


# ---- fallback by the source's status category (S5-79, proposal) ----------------------------------------
@pytest.mark.parametrize("attrs,attribute,expected", [
    ({"issue_type": "bug", "status": "Waiting on vendor", "status_category": "indeterminate"}, "change_state", "in_progress"),
    ({"issue_type": "bug", "status": "Parked", "status_category": "new"}, "change_state", "proposed"),
    ({"issue_type": "story", "status": "Shipped to EU", "status_category": "done"}, "status", "implemented"),
    ({"issue_type": "incident", "status": "Customer notified", "status_category": "indeterminate", "priority": "High"}, "status", "mitigated"),
])
def test_a_custom_state_falls_back_to_its_status_category(attrs, attribute, expected):
    gate = OntologyGate(load())
    r = rec(summary="x", **attrs)
    out = gate.check(r)
    assert out.status == MAPPED and gate.mapped_attributes(r, out)[attribute] == expected


def test_the_state_itself_beats_its_category_and_no_category_row_means_q_state(copy):
    gate = OntologyGate(load())
    r = rec(issue_type="bug", summary="x", status="Blocked", status_category="done")      # a row for Blocked: in_progress
    assert gate.mapped_attributes(r, gate.check(r))["change_state"] == "in_progress"
    unknown = rec(issue_type="bug", summary="x", status="Waiting on vendor", status_category="surprise")
    assert gate.check(unknown).code == Q_STATE                                           # a category no row names: no guess

    def drop_categories(data):
        for rows in data.values():
            if isinstance(rows, list):
                rows[:] = [r for r in rows if not str(r["source_state"]).startswith("category:")]
    edit_workflow(copy, drop_categories)
    strict = OntologyGate(load(copy))
    out = strict.check(rec(issue_type="bug", summary="x", status="Waiting on vendor", status_category="indeterminate"))
    assert out.status == REJECTED and out.code == Q_STATE                                # a pack that did not opt in stays strict
