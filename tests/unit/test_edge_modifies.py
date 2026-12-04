"""`modifies` edges (core 0.3.0; OI-59, OI-143): the change-target rules of the application pack turn a pull request's
changed files and a Jira issue's components into Change -[modifies]-> Service edges, and the graph adapters accept the
edge type. Only stated facts make an edge: an unmapped path or component, or a target that resolves to nothing, makes none."""
from pathlib import Path

import pytest
import yaml

from usep.core.access import AccessScope
from usep.core.clock import FakeClock
from usep.core.errors import ConfigError
from usep.core.models import EntityEvent, GraphEdge, GraphNode
from usep.edges.change_targets import load_change_target_rules, rules_from_change_targets
from usep.edges.domain import CARRIER, EdgeEnd, EdgeProjector, EdgeRule, TargetRow, lookup_keys
from usep.fabric_writer.domain import FabricWriter
from usep.graph.adapters.memory import MemoryGraphStore
from usep.link.adapters.memory import MemoryLinkIndex
from usep.metadata.adapters.memory import MemoryMetadataStore

T = "t1"
SCOPE = AccessScope(T, frozenset({"g"}), 3)
ONTOLOGY = Path(__file__).resolve().parents[2] / "ontology"
APP_PACK = ONTOLOGY / "packs" / "app" / "app-reference"

TARGETS = {"change_targets": [
    {"id": "git_pull_request_paths", "source_system": "git", "carrier_kind": "pull_request",
     "scope_field": "repository", "value_field": "changed_files[*]", "match": "prefix",
     "rows": [
         {"scope": "acme/mono", "value": "services/checkout/", "target": {"key_type": "repository", "value": "acme/checkout"}},
         {"scope": "acme/mono", "value": "services/checkout/pay/", "target": {"key_type": "repository", "value": "acme/pay"}},
         {"scope": "acme/other", "value": "services/", "target": {"key_type": "repository", "value": "acme/ghost"}},
         {"scope": "<owner/name>", "value": "<path/>", "target": {"key_type": "repository", "value": "<x>"}, "status": "placeholder"},
     ]},
    {"id": "jira_issue_components", "source_system": "jira", "carrier_kind": "issue",
     "when": {"issue_type": ["task", "bug", "change"]},
     "scope_field": "project", "value_field": "components[*]", "match": "exact",
     "rows": [{"scope": "CHK", "value": "Checkout", "target": {"key_type": "repository", "value": "acme/checkout"}}]},
]}


def ver(n):
    return f"2026-01-01T00:00:00.000Z#{n:06d}"


def pull_request(files, v=1, repo="acme/mono", entity="pr-7"):
    attrs = {"kind": "pull_request", "repository": repo, "title": "Change the basket total", "changed_files": list(files)}
    return EntityEvent(f"ev-{entity}-{v}", T, entity, "git", f"{repo}#7", ver(v), "h", "internal", "g",
                       "2026-01-01T00:00:00.000Z", attrs)


def issue(components, issue_type="bug", v=1, project="CHK", entity="chk-12"):
    attrs = {"kind": "issue", "key": "CHK-12", "project": project, "issue_type": issue_type, "components": list(components)}
    return EntityEvent(f"ev-{entity}-{v}", T, entity, "jira", "CHK-12", ver(v), "h", "internal", "g",
                       "2026-01-01T00:00:00.000Z", attrs)


class Rig:
    def __init__(self, targets=TARGETS):
        self.clock, self.store, self.graph, self.index = FakeClock(), MemoryMetadataStore(), MemoryGraphStore(), MemoryLinkIndex()
        self.writer = FabricWriter(self.store, self.clock)
        self.projector = EdgeProjector(self.store, self.graph, self.index, rules_from_change_targets(targets), self.clock)
        for entity, repo in (("svc-checkout", "acme/checkout"), ("svc-pay", "acme/pay")):
            self.index.bind(T, entity, [("repository", repo)], "x", "")
            self.node(entity)
        for change in ("pr-7", "chk-12"):
            self.node(change)

    def node(self, entity):
        self.graph.upsert_node(GraphNode(T, entity, {"name": entity}, ("g",), (), "v", "r", 1))

    def touched(self, change):
        return sorted(target.entity_id for _, target in self.graph.neighbours(T, change, "modifies", "out", SCOPE, 50).items)

    def changes(self, service):
        return sorted(e.from_id for e, _ in self.graph.neighbours(T, service, "modifies", "in", SCOPE, 50).items)


@pytest.fixture
def rig():
    return Rig()


# ---- the rules as data ---------------------------------------------------------------------------------------------
def test_change_targets_become_modifies_rules_from_the_change_itself():
    git, jira = rules_from_change_targets(TARGETS)
    assert (git.name, git.carrier_kind, git.edge_type) == ("git_pull_request_paths", "pull_request", "modifies")
    assert git.from_end == EdgeEnd(CARRIER, "") and git.to_end.match == "prefix" and git.to_end.scope_path == "repository"
    assert len(git.to_end.table) == 3                                     # the placeholder row is skipped
    assert jira.when == (("issue_type", ("bug", "change", "task")),) and jira.to_end.path == "components[*]"
    assert rules_from_change_targets(None) == [] and rules_from_change_targets({"change_targets": []}) == []


def test_the_reference_pack_file_loads_and_its_example_rows_are_placeholders():
    rules = load_change_target_rules(APP_PACK)
    assert [r.name for r in rules] == ["git_pull_request_paths", "jira_issue_components"]
    assert all(r.edge_type == "modifies" and r.to_end.table == () for r in rules)   # shape only: no real system is named
    assert load_change_target_rules(APP_PACK / "mappings") == []                     # no file, no rules


@pytest.mark.parametrize("change,message", [
    (lambda d: d.update(extra=1), "holds only change_targets"),
    (lambda d: d["change_targets"][0].update(guess=True), "a rule has keys"),
    (lambda d: d["change_targets"][0].update(match="fuzzy"), "exact or prefix"),
    (lambda d: d["change_targets"][0].pop("scope_field"), "scope_field is required"),
    (lambda d: d["change_targets"][0].update(when={"issue_type": "bug"}), "when is a map"),
    (lambda d: d["change_targets"][1].update(id="git_pull_request_paths"), "used twice"),
    (lambda d: d["change_targets"][0]["rows"][0].pop("target"), "a row needs"),
    (lambda d: d["change_targets"][0]["rows"][0].update(owner="x"), "a row has keys"),
    (lambda d: d["change_targets"][1]["rows"].append(
        {"scope": "chk", "value": " checkout ", "target": {"key_type": "repository", "value": "acme/pay"}}), "two targets"),
])
def test_a_wrong_table_fails_the_load(change, message):
    data = yaml.safe_load(yaml.safe_dump(TARGETS))
    change(data)
    with pytest.raises(ConfigError, match=message):
        rules_from_change_targets(data)


def test_lookup_takes_the_longest_prefix_inside_the_carriers_scope_and_never_guesses():
    end = rules_from_change_targets(TARGETS)[0].to_end
    attrs = {"repository": "Acme/Mono", "changed_files": ["services/checkout/pay/api.py", "services/checkout/cart.py",
                                                          "docs/readme.md", "Services/Checkout/x.py"]}
    assert lookup_keys(end, attrs) == [("repository", "acme/pay"), ("repository", "acme/checkout")]
    assert lookup_keys(end, {"repository": "acme/unknown", "changed_files": ["services/checkout/cart.py"]}) == []
    assert lookup_keys(end, {"changed_files": ["services/checkout/cart.py"]}) == []           # no scope on the record
    tie = EdgeEnd("", "f[*]", table=(TargetRow("s", "a/", "k", "one"), TargetRow("s", "a/", "k", "two")),
                  scope_path="scope", match="prefix")
    assert lookup_keys(tie, {"scope": "s", "f": ["a/x"]}) == []                              # two targets: no edge


# ---- derivation: Git ---------------------------------------------------------------------------------------------------
def test_a_pull_request_modifies_the_service_its_changed_files_are_mapped_to(rig):
    rig.writer.apply([pull_request(["services/checkout/cart.py", "services/checkout/tests/test_cart.py", "README.md"])])
    result = rig.projector.run_once(T)
    assert rig.touched("pr-7") == ["svc-checkout"] and result.edges_written == 1 and result.unresolved == 0
    [(edge, _)] = rig.graph.neighbours(T, "svc-checkout", "modifies", "in", SCOPE, 10).items
    assert (edge.from_id, edge.edge_type, edge.carrier_id, edge.rule, edge.source_system) == \
        ("pr-7", "modifies", "pr-7", "git_pull_request_paths", "git")


def test_files_under_two_mapped_paths_give_two_edges_and_the_longest_prefix_wins(rig):
    rig.writer.apply([pull_request(["services/checkout/pay/api.py", "services/checkout/cart.py"])])
    rig.projector.run_once(T)
    assert rig.touched("pr-7") == ["svc-checkout", "svc-pay"]


def test_a_pull_request_with_no_mapped_file_or_in_another_repository_makes_no_edge(rig):
    rig.writer.apply([pull_request(["docs/readme.md"]), pull_request(["services/checkout/cart.py"], repo="acme/elsewhere", entity="pr-8")])
    result = rig.projector.run_once(T)
    assert rig.changes("svc-checkout") == [] and result.edges_written == 0 and result.unresolved == 0


def test_a_mapped_path_whose_service_is_unknown_is_counted_and_makes_no_edge(rig):
    rig.writer.apply([pull_request(["services/x.py"], repo="acme/other")])
    result = rig.projector.run_once(T)
    assert result.edges_written == 0 and result.unresolved == 1


def test_a_later_version_of_the_pull_request_replaces_its_edges(rig):
    rig.writer.apply([pull_request(["services/checkout/cart.py"], v=1)])
    rig.projector.run_once(T)
    rig.writer.apply([pull_request(["services/checkout/pay/api.py"], v=2)])
    result = rig.projector.run_once(T)
    assert rig.touched("pr-7") == ["svc-pay"] and result.edges_removed == 1


# ---- derivation: Jira --------------------------------------------------------------------------------------------------
def test_an_issue_mapped_to_change_modifies_the_service_of_its_component(rig):
    rig.writer.apply([issue(["checkout", "Unmapped component"])])
    result = rig.projector.run_once(T)
    assert rig.touched("chk-12") == ["svc-checkout"] and result.unresolved == 0
    [(edge, _)] = rig.graph.neighbours(T, "chk-12", "modifies", "out", SCOPE, 10).items
    assert (edge.rule, edge.source_system) == ("jira_issue_components", "jira")


@pytest.mark.parametrize("kwargs", [{"issue_type": "story"}, {"issue_type": "incident"}, {"project": "PAY"}])
def test_an_issue_that_is_not_a_change_or_is_in_another_project_makes_no_edge(rig, kwargs):
    rig.writer.apply([issue(["Checkout"], **kwargs)])      # a story is a Requirement and an incident an Incident: not a Change
    assert rig.projector.run_once(T).edges_written == 0 and rig.changes("svc-checkout") == []


def test_both_sources_can_point_at_one_service(rig):
    rig.writer.apply([pull_request(["services/checkout/cart.py"]), issue(["Checkout"])])
    rig.projector.run_once(T)
    assert rig.changes("svc-checkout") == ["chk-12", "pr-7"]


def test_a_rule_condition_reads_a_list_field_and_ignores_case():
    rule = EdgeRule("r", "issue", "modifies", EdgeEnd(CARRIER, ""), EdgeEnd("k", "x"), when=(("labels", ("hotfix",)),))
    assert rule.applies_to({"kind": "issue", "labels": ["Ops", " HotFix "]})
    assert not rule.applies_to({"kind": "issue", "labels": ["ops"]}) and not rule.applies_to({"kind": "issue"})
    assert not rule.applies_to({"kind": "page", "labels": ["hotfix"]})


# ---- the graph adapters accept the edge type -----------------------------------------------------------------------------
def test_the_memory_graph_stores_and_walks_a_modifies_edge_both_ways():
    graph = MemoryGraphStore()
    for entity in ("chg", "svc"):
        graph.upsert_node(GraphNode(T, entity, {"name": entity}, ("g",), (), "v", "r", 1))
    graph.upsert_edge(GraphEdge(T, "chg", "modifies", "svc"))
    assert graph.degree(T, "chg", "modifies", "out") == 1 and graph.degree(T, "svc", "modifies", "in") == 1
    assert [t.entity_id for _, t in graph.neighbours(T, "chg", "modifies", "out", SCOPE, 10).items] == ["svc"]
    assert [t.entity_id for _, t in graph.neighbours(T, "svc", "modifies", "in", SCOPE, 10).items] == ["chg"]


def test_the_neo4j_adapter_accepts_modifies_and_builds_its_statements():
    pytest.importorskip("neo4j")
    from usep.graph.adapters import neo4j as adapter
    assert adapter.check_edge_type("modifies") == "modifies"
    assert "[r:`modifies`]" in adapter._put_edge_sql("modifies")


def test_the_graph_init_script_indexes_modifies_validity():
    cypher = (ONTOLOGY.parent / "platform-iac" / "compose" / "neo4j" / "schema.cypher").read_text(encoding="utf-8")
    for field in ("valid_from", "valid_to"):
        assert f"CREATE RANGE INDEX edge_modifies_{field} IF NOT EXISTS FOR ()-[r:modifies]-() ON (r.{field});" in cypher
