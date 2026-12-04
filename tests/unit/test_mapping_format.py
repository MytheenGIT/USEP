"""Mapping file format (ontology/MAPPING-FORMAT.md): the loader refuses a file that breaks it, and the
gate reads nested source field paths. Shipped mapping files are checked in test_ontology_bundle.py."""
import shutil
from pathlib import Path

import pytest
import yaml

from usep.core.errors import ConfigError
from usep.core.models import SourceRecord
from usep.ontology.bundle import OntologyBundle
from usep.ontology.gate import OntologyGate, resolve_field

ROOT = Path(__file__).resolve().parents[2] / "ontology"
PACKS = ["org.org-reference", "app.app-reference", "project.project-reference"]


@pytest.fixture
def copy(tmp_path):
    dest = tmp_path / "ontology"
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "tests", "tools"))
    return dest


def edit_git(copy, change):
    path = copy / "packs" / "app" / "app-reference" / "mappings" / "git.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def load(copy):
    return OntologyBundle.load(copy, PACKS, allow_reference=True)


def test_the_shipped_mapping_files_meet_the_format():
    bundle = OntologyBundle.load(ROOT, PACKS, allow_reference=True)
    assert {"git", "jira", "confluence"} <= set(bundle.mappings)


@pytest.mark.parametrize(
    "change,message",
    [
        (lambda d: d.update(mapings=[]), "unknown top-level key"),
        (lambda d: d["mappings"][0].update(entty="Service"), "unknown key"),
        (lambda d: d["mappings"][0].pop("source_object"), "source_object is required"),
        (lambda d: d["mappings"][0].update(relationship="owns", from_entity="Team"), "exactly one of"),
        (lambda d: (d["mappings"][0].pop("entity"), d["mappings"][0].pop("fields")), "exactly one of"),
        (lambda d: d["mappings"][4].update(fields={"name": "x"}), "fields only belong to an entity mapping"),
        (lambda d: d["mappings"][4].update(role="nonsense"), "unknown role"),
        (lambda d: d["mappings"][-2].update(relationship="teleports"), "unknown relationship"),
        (lambda d: d["mappings"][-2].pop("from_entity"), "needs from_entity"),
        (lambda d: d["mappings"][-2].update(to_entity="Spaceship"), "unknown concept"),
        (lambda d: d["mappings"][0].update(to_entity="Service"), "only belong to a relationship"),
        (lambda d: d["mappings"][0].update(when={"x": "not-a-list"}), "list of values"),
        (lambda d: d["mappings"].append(dict(d["mappings"][0])), "can never apply"),
        (lambda d: d.update(on_unmapped="drop"), "on_unmapped"),
    ],
)
def test_a_file_that_breaks_the_format_fails_the_load(copy, change, message):
    edit_git(copy, change)
    with pytest.raises(ConfigError, match=message):
        load(copy)


def test_the_same_object_with_different_when_values_is_allowed(copy):
    def change(d):
        first = dict(d["mappings"][0])
        first["when"] = {"language": ["go"]}
        d["mappings"].insert(0, first)
    edit_git(copy, change)
    load(copy)


def test_a_mapping_file_that_is_not_a_mapping_fails(copy):
    path = copy / "packs" / "app" / "app-reference" / "mappings" / "git.yml"
    path.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="must be a YAML mapping"):
        load(copy)


# ---- field paths -------------------------------------------------------------------------
def test_resolve_field_order_whole_key_then_nested_then_last_segment():
    assert resolve_field({"issue.summary": "flat"}, "issue.summary") == "flat"
    assert resolve_field({"issue": {"summary": "nested"}}, "issue.summary") == "nested"
    assert resolve_field({"issue": {"fields": {"summary": "deep"}}}, "issue.fields.summary") == "deep"
    assert resolve_field({"summary": "last"}, "issue.summary") == "last"
    assert resolve_field({"issue": {"summary": "n"}, "summary": "last"}, "issue.summary") == "n"
    assert resolve_field({"issue": "text"}, "issue.summary") is None
    assert resolve_field({}, "issue.summary") is None


def rec(**attributes) -> SourceRecord:
    return SourceRecord(
        tenant_id="t1", source_system="jira", source_id="PAY-1", source_version="2026-01-01T00:00:00.000Z#000001",
        content_hash="h", attributes=attributes, acl_ref="acl:x", classification="internal",
        extracted_at="2026-01-01T00:00:00.000Z", entity_type="issue",
    )


def test_the_gate_reads_a_nested_source_path():
    gate = OntologyGate(OntologyBundle.load(ROOT, PACKS, allow_reference=True))
    nested = rec(kind="issue", issue_type="task", issue={"summary": "Add retry", "status": "To Do", "key": "PAY-1"})
    assert gate.check(nested).ok
    missing = rec(kind="issue", issue_type="task", issue={"status": "To Do", "key": "PAY-1"})
    verdict = gate.check(missing)
    assert not verdict.ok and "name" in verdict.detail
