"""LLD 3.3 Table 8 in the graph projection (OI-102, S5-27): labels, name and summary, bitemporal fields, edge
validity, unsafe labels, replay, tenant isolation and the rebuild comparison (OI-102 b), through the projectors
and the memory adapter (the reference). The Neo4j statements are checked with a fake driver when the driver
library is installed; the real-server run is tests/contract/test_graph_neo4j.py (skipped without its env var)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from usep.core.access import AccessScope
from usep.core.clock import FakeClock
from usep.core.models import EntityEvent, GraphEdge
from usep.edges.domain import EdgeEnd, EdgeProjector, EdgeRule
from usep.fabric_writer.domain import FabricWriter
from usep.graph.adapters.memory import MemoryGraphStore
from usep.graph.compare import compare
from usep.graph.model import EntityNode, check_label, concept_of
from usep.link.adapters.memory import MemoryLinkIndex
from usep.metadata.adapters.memory import MemoryMetadataStore
from usep.projectors.domain import GraphProjector

T = "t1"
CORE = Path(__file__).resolve().parents[2] / "ontology" / "core" / "concepts.yml"
CONCEPT_IDS = [c["id"] for c in yaml.safe_load(CORE.read_text(encoding="utf-8"))["concepts"]]
DOMAINS = {"Service": "architecture", "Team": "business", "Change": "product"}
RULE = EdgeRule("codeowners_owns", "codeowners", "owns", EdgeEnd("team_handle", "rules[*].owners[*]"),
                EdgeEnd("repository", "repository"))
SCOPE = AccessScope(T, frozenset({"g"}), 3)


def ver(n):
    return f"2026-01-0{n}T00:00:00.000Z#{n:06d}"


def event(entity, attrs, v=1, tenant=T, source="git", sid=None) -> EntityEvent:
    return EntityEvent(f"ev-{tenant}-{entity}-{v}-{source}", tenant, entity, source, sid or f"src-{entity}", ver(v),
                       "h", "internal", "g", "2026-01-01T00:00:00.000Z", attrs)


class Rig:
    def __init__(self):
        self.clock, self.store, self.graph, self.index = FakeClock(), MemoryMetadataStore(), MemoryGraphStore(), MemoryLinkIndex()
        self.writer = FabricWriter(self.store, self.clock)
        self.concepts: dict[tuple[str, str], str] = {}          # stands in for the metadata store's entity concept
        self.nodes = self.node_projector(self.graph)
        self.edges = EdgeProjector(self.store, self.graph, self.index, [RULE], self.clock)

    def node_projector(self, graph):
        return GraphProjector(self.store, graph, self.clock, concepts=CONCEPT_IDS, concept_domains=DOMAINS,
                              concept_lookup=lambda t, e: self.concepts.get((t, e)))

    def commit(self, entity, concept, attrs, v=1, tenant=T, keys=()):
        self.concepts[(tenant, entity)] = concept
        for key in keys:
            self.index.bind(tenant, entity, [key], "x", "")
        self.writer.apply([event(entity, attrs, v, tenant)])

    def project(self, tenant=T):
        return self.nodes.run_once(tenant), self.edges.run_once(tenant)

    def seed_ownership(self):
        self.commit("svc", "Service", {"name": "checkout", "summary": "takes payments", "owner_ref": "team:platform"},
                    keys=[("repository", "acme/pay")])
        self.commit("team", "Team", {"name": "platform"}, keys=[("team_handle", "@platform")])
        self.commit("file1", "Change", {"name": "CODEOWNERS", "kind": "codeowners", "repository": "acme/pay",
                                        "rules": [{"pattern": "*", "owners": ["@platform"]}]}, v=2)
        self.project()


@pytest.fixture
def rig():
    return Rig()


# ---- labels and properties -------------------------------------------------------------------------------------
def test_every_core_concept_id_is_a_safe_label():
    assert CONCEPT_IDS and all(check_label(c, CONCEPT_IDS) == c for c in CONCEPT_IDS)


def test_node_has_entity_plus_concept_label_and_name_summary(rig):
    rig.seed_ownership()
    node = rig.graph.get_node(T, "svc")
    assert isinstance(node, EntityNode) and concept_of(node) == "Service"
    assert (node.name, node.summary, node.domain, node.owner_ref) == ("checkout", "takes payments", "architecture",
                                                                      "team:platform")
    assert rig.graph.export(T).nodes["svc"]["labels"] == ["Entity", "Service"]


def test_node_bitemporal_and_source_fields(rig):
    rig.clock.advance(3600)
    rig.commit("svc", "Service", {"name": "a"}, v=1)
    rig.writer.apply([event("svc", {"summary": "s"}, v=3, source="jira", sid="J-1")])
    rig.project()
    node = rig.graph.get_node(T, "svc")
    assert node.valid_from == "2026-01-03T00:00:00.000Z" and node.valid_to is None
    assert node.recorded_at == rig.clock.iso()
    assert (node.source_system, node.source_id, node.source_version) == ("jira", "J-1", ver(3))   # newest source


def test_non_text_name_is_not_indexed(rig):
    rig.commit("svc", "Service", {"name": 42})
    rig.project()
    node = rig.graph.get_node(T, "svc")
    assert node.name is None and node.properties["name"] == 42


def test_edges_carry_validity_times(rig):
    rig.seed_ownership()
    [(edge, team)] = rig.graph.neighbours(T, "svc", "owns", "in", SCOPE, 10).items
    assert team.entity_id == "team" and edge.valid_from == "2026-01-02T00:00:00.000Z"   # the carrier's valid time
    assert edge.valid_to is None and edge.recorded_at == rig.clock.iso()


# ---- labels that must not reach a query ------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["Spaceship", "service", "Svc`) DETACH DELETE n //", "Entity", ""])
def test_projector_refuses_an_unknown_or_unsafe_concept(rig, bad):
    rig.commit("svc", bad, {"name": "a"})
    result, _ = rig.project()
    node = rig.graph.get_node(T, "svc")
    assert concept_of(node) is None and rig.graph.export(T).nodes["svc"]["labels"] == ["Entity"]
    assert result.labels_refused == (1 if bad else 0) and result.nodes_written == 1


def test_without_concept_ids_no_label_is_written(rig):
    rig.concepts[(T, "svc")] = "Service"
    rig.writer.apply([event("svc", {"name": "a"})])
    result = GraphProjector(rig.store, rig.graph, rig.clock, concept_lookup=lambda t, e: "Service").run_once(T)
    assert concept_of(rig.graph.get_node(T, "svc")) is None and result.labels_refused == 1


def test_adapter_refuses_a_label_outside_its_concept_list():
    graph = MemoryGraphStore(concepts=["Service"])
    with pytest.raises(ValueError):
        graph.upsert_node(EntityNode(T, "e", {}, ("g",), (), "v", "r", 1, concept="Team"))
    assert graph.get_node(T, "e") is None


def test_re_typing_is_logged_and_not_applied(rig, caplog):
    rig.commit("svc", "Service", {"name": "a"})
    rig.project()
    rig.concepts[(T, "svc")] = "Team"
    rig.writer.apply([event("svc", {"name": "b"}, v=2)])
    with caplog.at_level("WARNING", logger="usep.graph"):
        result, _ = rig.project()
    node = rig.graph.get_node(T, "svc")
    assert concept_of(node) == "Service" and node.name == "b" and result.retypes_refused == 1
    assert "refused to re-type" in caplog.text


# ---- replay, tenants, rebuild ----------------------------------------------------------------------------------
def test_replay_changes_nothing(rig):
    rig.seed_ownership()
    before = rig.graph.export(T)
    rig.store._watermarks.clear()          # replay everything from position zero, later
    rig.clock.advance(600)
    rig.project()
    assert compare(before, rig.graph.export(T), ignore=()) == []      # recorded_at included: nothing moved


def test_tenants_are_isolated(rig):
    rig.commit("svc", "Service", {"name": "one"}, tenant="t1")
    rig.commit("svc", "Team", {"name": "two"}, tenant="t2")
    rig.project("t1")
    assert rig.graph.get_node("t2", "svc") is None
    rig.project("t2")
    assert concept_of(rig.graph.get_node("t1", "svc")) == "Service"
    assert concept_of(rig.graph.get_node("t2", "svc")) == "Team" and rig.graph.retype_refused == 0
    assert set(rig.graph.export("t2").nodes) == {"svc"} and rig.graph.export("t2").edges == {}


def test_rebuild_into_a_fresh_graph_gives_the_same_graph(rig):
    rig.seed_ownership()
    rig.writer.apply([event("svc", {"name": "checkout-v2"}, v=4)])
    rig.project()
    rig.clock.advance(3600)
    fresh = MemoryGraphStore()
    rig.store._watermarks.clear()
    rig.node_projector(fresh).run_once(T)
    EdgeProjector(rig.store, fresh, rig.index, [RULE], rig.clock).run_once(T)
    assert compare(rig.graph.export(T), fresh.export(T)) == []
    assert compare(rig.graph.export(T), fresh.export(T), ignore=())          # only the projection time differs
    assert all("recorded_at" in line for line in compare(rig.graph.export(T), fresh.export(T), ignore=()))


def test_compare_reports_a_missing_edge_and_a_changed_field(rig):
    rig.seed_ownership()
    other = MemoryGraphStore()
    for node in (rig.graph.get_node(T, "svc"), rig.graph.get_node(T, "team")):
        other.upsert_node(node)
    lines = compare(rig.graph.export(T), other.export(T))
    assert "node file1 only in the first" in lines and "edge team-owns-svc only in the first" in lines


# ---- Neo4j statements (fake driver) ----------------------------------------------------------------------------
class _Tx:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def run(self, query, **params):
        self.log.append((" ".join(query.split()), params))
        return iter(self.rows(query) if self.rows else [])


class _Session:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute_write(self, fn):
        return fn(_Tx(self.log, self.rows))

    def execute_read(self, fn):
        return fn(_Tx(self.log, self.rows))


class _Driver:
    def __init__(self, rows=None):
        self.log, self.rows = [], rows

    def session(self, database=None):
        return _Session(self.log, self.rows)


def _neo4j():
    pytest.importorskip("neo4j")
    from usep.graph.adapters import neo4j as g
    return g


def test_neo4j_writes_the_label_and_every_value_as_a_parameter():
    g = _neo4j()
    driver = _Driver()
    node = EntityNode(T, "e1", {"name": "x"}, ("g",), (), "vf", "ra", 1, concept="Service", domain="architecture",
                      name="checkout'}) DETACH DELETE n //", summary="s", source_version="sv")
    g.Neo4jGraphStore(driver, create_schema=False, concepts=CONCEPT_IDS).upsert_node(node)
    query, params = driver.log[-1]
    assert "SET n:`Service`" in query and "checkout" not in query and "tenant_id: $t" in query
    assert params["name"] == node.name and params["concept"] == "Service" and params["valid_to"] is None
    assert params["t"] == T and params["source_version"] == "sv"


def test_neo4j_refuses_an_unsafe_label_before_any_statement():
    g = _neo4j()
    driver = _Driver()
    with pytest.raises(ValueError):
        g.Neo4jGraphStore(driver, create_schema=False).upsert_node(
            EntityNode(T, "e1", {}, ("g",), (), "v", "r", 1, concept="Svc`) DETACH DELETE n //"))
    assert driver.log == []


def test_neo4j_replay_of_an_equal_node_writes_nothing():
    g = _neo4j()
    node = EntityNode(T, "e1", {"name": "x"}, ("g",), (), "vf", "ra", 1, concept="Service", name="x")
    stored = {"entity_id": "e1", "properties_json": '{"name": "x"}', "acl_refs": ["g"], "conflicted": [],
              "valid_from": "vf", "recorded_at": "older", "sensitivity": 1, "concept": "Service", "domain": None,
              "name": "x", "summary": None, "owner_ref": None, "source_system": None, "source_id": None,
              "source_version": None, "valid_to": None, "placeholder": False}
    driver = _Driver(rows=lambda q: [stored] if "AS placeholder" in q else [])
    store = g.Neo4jGraphStore(driver, create_schema=False)
    store.upsert_node(node)
    assert [q for q, _ in driver.log if q.startswith("MERGE")] == []          # only the read ran
    store.upsert_node(EntityNode(T, "e1", {"name": "x"}, ("g",), (), "vf", "rb", 1, concept="Team", name="x"))
    assert store.retype_refused == 1
    assert not any("SET n:`Team`" in q for q, _ in driver.log)


def test_neo4j_edges_carry_times_and_keep_recorded_at_on_equal_signature():
    g = _neo4j()
    sql = " ".join(g._put_edge_sql("owns").split())
    assert "r.recorded_at = CASE WHEN r.signature = e.signature THEN r.recorded_at ELSE e.recorded_at END" in sql
    assert sql.index("CASE WHEN r.signature") < sql.index("r.signature = e.signature,")    # decided before it moves
    assert "r.valid_from = e.valid_from" in sql and "r.valid_to = e.valid_to" in sql
    row = g._edge_row(GraphEdge(T, "a", "owns", "b"))
    assert row["valid_from"] is None and len(row["signature"]) == 64


def test_neo4j_new_statements_name_the_tenant():
    g = _neo4j()
    for sql in (g._upsert_node_sql("Service"), g._GET_STORED, g._EXPORT_NODES, g._EXPORT_EDGES):
        assert "tenant_id: $t" in sql
