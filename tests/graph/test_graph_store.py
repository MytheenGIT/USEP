"""Graph store port: contract on the memory store, statement checks on the Neo4j adapter, sync from the projector, watermark event.

The Neo4j adapter has not run against a real server. These tests check the statements it writes and that its read-back converts
what its write converts; run the contract against a real Neo4j when one exists (set up later, per the infrastructure rule).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from tests.fabric.helpers import T, edge, node, ref, retraction
from tests.fabric.memory_store import MemoryFabricStore
from tests.fake_s3 import FakeS3
from tests.graph.test_committed_graph import SVC, TEAM, VIEW, ListBus, commit, project, team_owns_service
from usep.adapters.s3.event_bus import S3EventBus
from usep.fabric.topics import register_commit_schemas, register_watermark_schema
from usep.graph.adapters.memory import MemoryGraphStore
from usep.graph.adapters.neo4j.store import Neo4jGraphStore, node_props, edge_props, schema_statements
from usep.graph.committed import WATERMARK_TOPIC, CommittedGraphProjector
from usep.graph.model import GraphEdge, GraphNode, KnowledgeGraph
from usep.ports.event_bus import SchemaRegistry


def n(i, concept="Service", tenant=T, **kw):
    return GraphNode(i, concept, f"name-{i}", {"k": 1}, "jira", i, tenant, ("architecture",), {"evidence_ref": "e"}, {"ontology": "d"},
                     "2026-01-01T00:00:00Z", None, 1, None, False, **kw)


def e(i, a, b, rel="depends_on", tenant=T):
    return GraphEdge(a, b, rel, "EXTRACTED", 1.0, "ev", tenant, i, "jira", versions={"ontology": "d"})


# ---- contract: the behaviour every adapter must have (run here on the memory store) ---------------------------
@pytest.fixture(params=["memory"])
def store(request):
    return MemoryGraphStore()


def test_upsert_read_and_replay(store):
    store.upsert_nodes(T, [n("a"), n("b")])
    store.upsert_edges(T, [e("e1", "a", "b")])
    store.upsert_nodes(T, [n("a"), n("b")])                         # a replay changes nothing
    store.upsert_edges(T, [e("e1", "a", "b")])
    g = store.read(T)
    assert [x.entity_id for x in g.nodes] == ["a", "b"] and [x.edge_id for x in g.edges] == ["e1"]


def test_an_edge_needs_both_ends(store):
    store.upsert_nodes(T, [n("a")])
    with pytest.raises(ValueError):
        store.upsert_edges(T, [e("e1", "a", "missing")])


def test_delete_node_removes_its_edges(store):
    store.upsert_nodes(T, [n("a"), n("b")])
    store.upsert_edges(T, [e("e1", "a", "b")])
    store.delete_nodes(T, ["b"])
    g = store.read(T)
    assert [x.entity_id for x in g.nodes] == ["a"] and g.edges == []


def test_no_call_crosses_tenants(store):
    store.upsert_nodes(T, [n("a")])
    with pytest.raises(ValueError):
        store.upsert_nodes("tenant-b", [n("x")])                    # item says T, call says tenant-b
    store.upsert_nodes("tenant-b", [n("x", tenant="tenant-b")])
    assert [x.entity_id for x in store.read(T).nodes] == ["a"]
    store.delete_nodes("tenant-b", ["a"])                           # another tenant's delete does not touch T
    assert [x.entity_id for x in store.read(T).nodes] == ["a"]


# ---- Neo4j statements --------------------------------------------------------------------------------------
class FakeSession:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, cypher, **params):
        self.log.append((cypher, params))
        return iter(self.rows.pop(0) if self.rows else [])


class FakeDriver:
    def __init__(self, rows=()):
        self.log, self.rows, self.db = [], list(rows), None

    def session(self, database=None):
        self.db = database
        return FakeSession(self.log, self.rows)


def test_neo4j_statements_filter_on_tenant_use_parameters_and_merge():
    d = FakeDriver()
    s = Neo4jGraphStore(d, "usep")
    s.upsert_nodes(T, [n("a"), n("b", "Team")])
    s.upsert_edges(T, [e("e1", "a", "b")])
    s.delete_edges(T, ["e1"])
    s.delete_nodes(T, ["a"])
    assert d.db == "usep" and len(d.log) == 5                       # one statement per label (2), one per type (1), two deletes
    for cypher, params in d.log:
        assert "$t" in cypher and params["t"] == T                 # every statement is tenant-scoped (ADR-10)
        assert "name-" not in cypher and T not in cypher           # values are parameters, never text
    assert all("MERGE" in c for c, _ in d.log[:3]) and "DETACH DELETE" in d.log[4][0]
    assert any(" n:Team" in c or "n:Team" in c for c, _ in d.log) and any("n:Service" in c for c, _ in d.log)


@pytest.mark.parametrize("bad", ["Service) DETACH DELETE (x", "a b", "", "1abc", "x" * 80])
def test_neo4j_refuses_an_unsafe_label_or_type(bad):
    s = Neo4jGraphStore(FakeDriver())
    with pytest.raises(ValueError):
        s.upsert_nodes(T, [n("a", bad)])
    with pytest.raises(ValueError):
        s.upsert_edges(T, [e("e1", "a", "b", rel=bad)])


def test_neo4j_refuses_another_tenants_item():
    with pytest.raises(ValueError):
        Neo4jGraphStore(FakeDriver()).upsert_nodes(T, [n("a", tenant="tenant-b")])


def test_neo4j_read_converts_back_what_write_converts():
    a, b = n("a"), n("b", "Team")
    ed = e("e1", "a", "b")
    d = FakeDriver(rows=[[{"p": node_props(a)}, {"p": node_props(b)}],
                         [{"source": "a", "target": "b", "relation": "depends_on", "p": edge_props(ed)}]])
    g = Neo4jGraphStore(d).read(T)
    assert g == KnowledgeGraph([a, b], [ed])


def test_schema_statements_cover_the_lld_indexes():
    text = " ".join(schema_statements())
    assert "tenant_id, n.entity_id" in text and "FULLTEXT" in text and "valid_from" in text


# ---- projector: sync and watermark ---------------------------------------------------------------------------
def test_sync_writes_only_the_difference_and_follows_a_retraction():
    store, ev_store = MemoryGraphStore(), MemoryFabricStore()
    p = project(commit(*team_owns_service(), store=ev_store))
    assert p.sync(store) == {"nodes_written": 2, "edges_written": 1, "nodes_deleted": 0, "edges_deleted": 0}
    assert p.sync(store) == {"nodes_written": 0, "edges_written": 0, "nodes_deleted": 0, "edges_deleted": 0}
    for ev in commit(retraction(sid="S-1", at="2030-01-01T00:00:00Z"), store=ev_store):
        p.apply(ev)
    assert p.sync(store) == {"nodes_written": 0, "edges_written": 0, "nodes_deleted": 1, "edges_deleted": 1}
    g = store.read(T)
    assert [x.name for x in g.nodes] == ["Payments"] and g.edges == []


def test_a_rebuilt_projector_and_store_match_the_live_one():
    events = commit(*team_owns_service())
    live, rebuilt = MemoryGraphStore(), MemoryGraphStore()
    project(events).sync(live)
    project(list(events)).sync(rebuilt)
    assert live.read(T) == rebuilt.read(T)


def test_watermark_event_is_published_with_the_position():
    reg = SchemaRegistry()
    register_commit_schemas(reg)
    register_watermark_schema(reg)
    bus = S3EventBus(FakeS3(), "b", reg, partitions=4)
    p = project(commit(*team_owns_service()))
    ev = p.publish_watermark(bus)
    assert ev.topic == WATERMARK_TOPIC and ev.tenant_id == T and ev.payload["applied"] == 3
    assert set(ev.payload["position"]) == {"commit.entity", "commit.edge"}
    got = bus.poll(WATERMARK_TOPIC, "t")
    assert len(got) == 1 and got[0].event.key == f"{T}|graph"
