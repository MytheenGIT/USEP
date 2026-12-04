import pytest

from usep.core.access import AccessScope
from usep.core.clock import FakeClock
from usep.core.config import Config
from usep.core.models import DeletionEvent, EntityEvent, GraphNode
from usep.edges.domain import EdgeEnd, EdgeProjector, EdgeRule, extract_values, rules_from_config
from usep.fabric_writer.domain import FabricWriter
from usep.graph.adapters.memory import MemoryGraphStore
from usep.link.adapters.memory import MemoryLinkIndex
from usep.metadata.adapters.memory import MemoryMetadataStore

T = "t1"
RULE = EdgeRule("codeowners_owns", "codeowners", "owns", EdgeEnd("team_handle", "rules[*].owners[*]"),
                EdgeEnd("repository", "repository"))
SCOPE = AccessScope(T, frozenset({"g"}), 3)


def ver(n):
    return f"2026-01-01T00:00:00.000Z#{n:06d}"


def carrier(v=1, owners=("@platform",), kind="codeowners", repo="acme/pay", entity="file1", extra=None) -> EntityEvent:
    attrs = {"kind": kind, "repository": repo, "rules": [{"pattern": "*", "owners": list(owners)}]}
    attrs.update(extra or {})
    return EntityEvent(f"ev{v}", T, entity, "git", "acme/pay:CODEOWNERS", ver(v), "h", "internal", "g",
                       "2026-01-01T00:00:00.000Z", attrs)


class Rig:
    def __init__(self, rules=(RULE,)):
        self.clock, self.store, self.graph, self.index = FakeClock(), MemoryMetadataStore(), MemoryGraphStore(), MemoryLinkIndex()
        self.writer = FabricWriter(self.store, self.clock)
        self.projector = EdgeProjector(self.store, self.graph, self.index, rules, self.clock, batch_size=3)
        for entity, key in (("team-platform", ("team_handle", "@platform")), ("team-sec", ("team_handle", "@security")),
                            ("repo-pay", ("repository", "acme/pay"))):
            self.index.bind(T, entity, [key], "x", "")
            self.graph.upsert_node(GraphNode(T, entity, {"name": entity}, ("g",), (), "v", "r", 1))

    def owners(self):
        page = self.graph.neighbours(T, "repo-pay", "owns", "in", SCOPE, 50)
        return [e.from_id for e, _ in page.items]


@pytest.fixture
def rig():
    return Rig()


# ---- path extraction and config -------------------------------------------------------------------------------
def test_extract_values_follows_keys_and_list_markers():
    attrs = {"repository": "r", "rules": [{"owners": ["@a", "@b"]}, {"owners": ["@b", "@c"]}, {"pattern": "x"}]}
    assert extract_values(attrs, "repository") == ["r"]
    assert extract_values(attrs, "rules[*].owners[*]") == ["@a", "@b", "@c"]     # unique, in order
    assert extract_values(attrs, "missing") == [] and extract_values(attrs, "rules[*].nothing[*]") == []


def test_extract_values_ignores_non_strings_and_rejects_bad_paths():
    assert extract_values({"n": 5, "l": [1, "x", None, ""]}, "n") == []
    assert extract_values({"l": [1, "x", None, ""]}, "l[*]") == ["x"]
    with pytest.raises(ValueError):
        extract_values({}, "a..b")


def test_rules_are_read_from_config_sections():
    config = Config({"edges": {"rules": {"r1": {"carrier_kind": "k", "edge_type": "owns", "weight": 0.5,
                                                "from": {"key_type": "a", "path": "x"},
                                                "to": {"key_type": "b", "path": "y"}}}}})
    [rule] = rules_from_config(config.section("edges.rules"))
    assert (rule.name, rule.carrier_kind, rule.edge_type, rule.weight) == ("r1", "k", "owns", 0.5)
    assert rule.from_end == EdgeEnd("a", "x") and rule.to_end == EdgeEnd("b", "y")
    assert rules_from_config(None) == []


# ---- derivation ----------------------------------------------------------------------------------------------------
def test_an_ownership_edge_is_derived_from_the_carriers_facts(rig):
    rig.writer.apply([carrier()])
    result = rig.projector.run_once(T)
    assert rig.owners() == ["team-platform"] and result.edges_written == 1
    [(edge, _)] = rig.graph.neighbours(T, "repo-pay", "owns", "in", SCOPE, 10).items
    assert (edge.carrier_id, edge.rule, edge.edge_type, edge.source_system) == ("file1", "codeowners_owns", "owns", "git")


def test_every_owner_gets_an_edge_to_the_repository(rig):
    rig.writer.apply([carrier(owners=("@platform", "@security"))])
    rig.projector.run_once(T)
    assert sorted(rig.owners()) == ["team-platform", "team-sec"]


def test_an_owner_removed_from_the_file_loses_its_edge_and_the_others_stay(rig):
    rig.writer.apply([carrier(v=1, owners=("@platform", "@security"))])
    rig.projector.run_once(T)
    rig.writer.apply([carrier(v=2, owners=("@platform",))])
    result = rig.projector.run_once(T)
    assert rig.owners() == ["team-platform"] and result.edges_removed == 1 and result.edges_written == 1   # only @security dropped


def test_a_carrier_of_another_kind_produces_nothing(rig):
    rig.writer.apply([carrier(kind="adr")])
    assert rig.projector.run_once(T).edges_written == 0 and rig.owners() == []


def test_an_unknown_handle_writes_no_edge_and_is_counted(rig):
    rig.writer.apply([carrier(owners=("@platform", "@nobody"))])
    result = rig.projector.run_once(T)
    assert rig.owners() == ["team-platform"] and result.unresolved == 1


def test_a_handle_that_resolves_later_is_picked_up_when_the_carrier_is_projected_again(rig):
    rig.writer.apply([carrier(v=1, owners=("@late",))])
    assert rig.projector.run_once(T).unresolved == 1
    rig.index.bind(T, "team-late", [("team_handle", "@late")], "x", "")
    assert rig.owners() == []                       # the known limit: nothing re-triggers the carrier by itself
    rig.writer.apply([carrier(v=2, owners=("@late",), extra={"touched": True})])
    rig.projector.run_once(T)
    assert rig.graph.degree(T, "team-late", "owns", "out") == 1


def test_an_ambiguous_key_writes_no_edge(rig):
    class Ambiguous:
        def find(self, tenant_id, keys):
            return {"team-platform", "team-sec"}

    rig.projector._index = Ambiguous()
    rig.writer.apply([carrier()])
    result = rig.projector.run_once(T)
    assert rig.owners() == [] and result.unresolved >= 1


def test_deleting_the_carrier_clears_its_edges(rig):
    rig.writer.apply([carrier(owners=("@platform", "@security"))])
    rig.projector.run_once(T)
    rig.writer.delete([DeletionEvent(T, "git", "acme/pay:CODEOWNERS", ver(9), "2026-01-02T00:00:00.000Z")])
    result = rig.projector.run_once(T)
    assert rig.owners() == [] and result.edges_removed == 2


def test_an_unresolved_conflict_attribute_is_not_used(rig):
    other = EntityEvent("evx", T, "file1", "wiki", "page", ver(1), "h", "internal", "g", "2026-01-01T00:00:00.000Z",
                        {"repository": "acme/other"})
    rig.writer.apply([carrier(), other])          # two sources disagree on `repository`; no precedence rule
    rig.projector.run_once(T)
    assert rig.owners() == []                     # the disputed endpoint is left out, not guessed


def test_a_second_run_with_nothing_new_changes_nothing(rig):
    rig.writer.apply([carrier()])
    rig.projector.run_once(T)
    again = rig.projector.run_once(T)
    assert again.rows_read == 0 and rig.owners() == ["team-platform"]


def test_replaying_from_zero_rebuilds_the_same_edges(rig):
    rig.writer.apply([carrier(owners=("@platform", "@security"))])
    rig.projector.run_once(T)
    before = sorted(rig.owners())
    rig.graph = fresh = MemoryGraphStore()
    rig.projector._graph = fresh
    for entity in ("team-platform", "team-sec", "repo-pay"):
        fresh.upsert_node(GraphNode(T, entity, {"name": entity}, ("g",), (), "v", "r", 1))
    rig.store._watermarks.clear()
    rig.projector.run_once(T)
    assert sorted(rig.owners()) == before


def test_a_self_edge_is_never_written(rig):
    rig.index.bind(T, "repo-pay", [("team_handle", "@same")], "x", "")
    rig.writer.apply([carrier(owners=("@same",))])
    assert rig.projector.run_once(T).edges_written == 0


def test_the_edge_set_respects_batches_across_many_carriers(rig):
    rig.writer.apply([carrier(entity=f"f{i}", owners=("@platform",)) for i in range(7)])
    result = rig.projector.run_once(T)
    assert result.carriers >= 7 and rig.owners() == ["team-platform"]   # same edge from seven carriers: one edge
