"""Pack pieces that reach the running system (S5-79, OI-152): change targets into the edge projector, pack concepts into the
context engine's ontology port."""
import shutil
from pathlib import Path

import pytest

from usep.context_engine.adapters.memory import MemoryOntology
from usep.context_engine.adapters.ontology import DtoOntology
from usep.core.config import Config
from usep.core.errors import ConfigError
from usep.ingest.run import build_edge_projector
from usep.ontology.bundle import OntologyBundle
from usep.ontology.view import load_ontology_dto

ROOT = Path(__file__).resolve().parents[2] / "ontology"
PACKS = ["org.org-reference", "app.app-reference", "project.project-reference"]


def test_the_bundle_loads_the_change_target_rules_of_its_application_packs():
    bundle = OntologyBundle.load(ROOT, PACKS, allow_reference=True)
    assert [r.name for r in bundle.change_target_rules] == ["git_pull_request_paths", "jira_issue_components"]
    none = OntologyBundle.load(ROOT, ["org.org-reference"], allow_reference=True)
    assert none.change_target_rules == ()


def test_two_application_packs_may_not_name_one_rule(tmp_path):
    root = tmp_path / "ontology"
    shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns("__pycache__", "tests", "tools"))
    src = root / "packs/app/app-reference/change-targets.yml"
    shutil.copy(src, root / "packs/app/retail-app-reference/change-targets.yml")
    with pytest.raises(ConfigError, match="defined twice"):
        OntologyBundle.load(root, ["industry.retail-reference", *PACKS, "app.retail-app-reference"], allow_reference=True)


def test_the_edge_projector_gets_the_change_target_rules_beside_the_config_rules():
    cfg = Config({"ontology": {"dir": str(ROOT), "packs": PACKS, "allow_reference_packs": True},
                  "edges": {"rules": {"manifest_depends_on": {
                      "carrier_kind": "manifest", "edge_type": "depends_on",
                      "from": {"key_type": "repository", "path": "repository"},
                      "to": {"key_type": "package", "path": "dependency_keys[*]"}}}}})
    projector = build_edge_projector(cfg, None, None, None)
    assert [r.name for r in projector._rules] == ["manifest_depends_on", "git_pull_request_paths", "jira_issue_components"]
    plain = build_edge_projector(Config({"edges": {"rules": {}}}), None, None, None)
    assert plain._rules == []


def test_the_engine_ontology_knows_pack_concepts_and_their_subclass_edges():
    dto = load_ontology_dto(ROOT, PACKS, allow_reference=True)
    onto = DtoOntology(dto)
    assert onto.canonical_type("application") == "Application" and onto.domain_of("Application") == "architecture"
    assert MemoryOntology().canonical_type("Application") is None                      # the core list alone refuses it
    assert onto.relationship_allowed("depends_on", "Application", "Service")           # an Application is a Service
    assert onto.relationship_allowed("owns", "Team", "Application")
    assert not onto.relationship_allowed("owns", "Service", "Team")
    assert not onto.relationship_allowed("modifies", "Service", "Change")
    assert onto.digest == dto["digest"]
