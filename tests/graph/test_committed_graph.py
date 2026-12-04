"""The serving graph is projected from committed changes (writer -> outbox -> bus -> projector), not from pipeline events."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from tests.fabric.helpers import edge, node, ref, retraction, T
from tests.fabric.memory_store import MemoryFabricStore
from tests.fake_s3 import FakeS3
from tests.pipeline.helpers import ONT, PINS
from usep.adapters.s3.event_bus import S3EventBus
from usep.core.ids import utc_now_iso, uuid7
from usep.fabric import FabricWriter, OutboxRelay
from usep.fabric.topics import register_commit_schemas
from usep.graph.committed import APPLIED, IGNORED, REJECTED, STALE, CommittedGraphProjector
from usep.graph.export_filter import restrict_for_export
from usep.ontology.bundle import OntologyBundle
from usep.ontology.view import OntologyView
from usep.ports.event_bus import Event, SchemaRegistry

VIEW = OntologyView(OntologyBundle.load(ONT, [p.replace("@0.1.0", "") for p in PINS], allow_reference=True), ONT)


class ListBus:
    """Collects what the relay publishes, as events."""

    def __init__(self):
        self.events = []

    def publish(self, topic, key, type, tenant_id, payload, headers=None):
        self.events.append(Event(str(uuid7()), topic, key, tenant_id, type, 1, utc_now_iso(), payload, headers or {}))


def commit(*events, store=None):
    store = store or MemoryFabricStore()
    w, bus = FabricWriter(store), ListBus()
    for e in events:
        w.handle(e)
    OutboxRelay(store, bus).drain()
    return bus.events


def project(events, tenant=T):
    p = CommittedGraphProjector(VIEW, tenant)
    for e in events:
        p.apply(e)
    return p


TEAM, SVC = ref("T-1", type="Team"), ref("S-1", type="Service")


def team_owns_service(**kw):
    return [node(sid="T-1", type="Team", name="Payments", **kw), node(sid="S-1", type="Service", name="Checkout", **kw),
            edge(TEAM, SVC, rel="owns")]


def test_committed_nodes_and_edge_reach_the_graph():
    g, problems = project(commit(*team_owns_service())).graph()
    assert sorted(n.concept for n in g.nodes) == ["Service", "Team"] and problems == []
    assert [(e.relation) for e in g.edges] == ["owns"]
    assert {n.name for n in g.nodes} == {"Payments", "Checkout"} and all(n.tenant_id == T for n in g.nodes)


def test_an_edge_committed_before_its_nodes_waits_then_joins():
    store = MemoryFabricStore()
    events = commit(edge(TEAM, SVC, rel="owns"), store=store)
    p = project(events)
    g, problems = p.graph()
    assert g.edges == [] and [x.code for x in problems] == ["pending"]
    more = commit(node(sid="T-1", type="Team"), node(sid="S-1", type="Service"), store=store)
    for e in more:
        p.apply(e)
    g, problems = p.graph()
    assert len(g.nodes) == 2 and len(g.edges) == 1 and problems == []


def test_a_retraction_removes_the_node_and_its_edges_and_an_old_event_cannot_bring_them_back():
    full = commit(*team_owns_service(), retraction(sid="S-1", at="2030-01-01T00:00:00Z"))
    p = project(full)
    g, _ = p.graph()
    assert [n.name for n in g.nodes] == ["Payments"] and g.edges == []
    # replaying the older "committed" events afterwards is stale
    assert {p.apply(e) for e in full[:2]} == {STALE}
    assert [n.name for n in p.graph()[0].nodes] == ["Payments"]


def test_duplicates_and_other_tenants():
    events = commit(*team_owns_service())
    p = project(events)
    assert [p.apply(e) for e in events] == [STALE] * len(events)
    other = CommittedGraphProjector(VIEW, "tenant-b")
    assert {other.apply(e) for e in events} == {IGNORED} and other.graph()[0].nodes == []


def test_malformed_changes_are_rejected_not_raised():
    p = CommittedGraphProjector(VIEW, T)
    bad = Event(str(uuid7()), "commit.entity", "k", T, "entity.committed", 1, utc_now_iso(), {"entity_id": "x"})
    other = Event(str(uuid7()), "entity.engineering", "k", T, "x", 1, utc_now_iso(), {})
    assert (p.apply(bad), p.apply(other)) == (REJECTED, REJECTED)


def test_an_edge_the_ontology_does_not_allow_is_held_back_and_listed():
    wrong = edge(SVC, TEAM, rel="owns")                            # a Service cannot own a Team
    g, problems = project(commit(*team_owns_service()[:2], wrong)).graph()
    assert g.edges == [] and [x.code for x in problems] == ["endpoint_type"]
    unk = edge(TEAM, SVC, rel="eats", key="k-eats")
    g, problems = project(commit(*team_owns_service()[:2], unk)).graph()
    assert g.edges == [] and [x.code for x in problems] == ["unknown_relationship"]


def test_an_unknown_concept_is_held_back():
    g, problems = project(commit(node(sid="X-1", type="Gadget"))).graph()
    assert g.nodes == [] and [x.code for x in problems] == ["unknown_concept"]


def test_a_new_row_version_updates_the_node_in_place():
    events = commit(node(sid="S-1", type="Service", name="Checkout", valid_from="2026-01-01T00:00:00Z", version="1"),
                    node(sid="S-1", type="Service", name="Checkout v2", valid_from="2026-02-01T00:00:00Z", version="2", key="k2"))
    g, _ = project(events).graph()
    assert [n.name for n in g.nodes] == ["Checkout v2"]


def test_rebuild_from_the_same_events_gives_the_same_graph():
    events = commit(*team_owns_service())
    a, b = project(events).graph()[0], project(list(events)).graph()[0]
    assert a == b


def test_export_filter_drops_restricted_nodes_and_their_edges():
    events = commit(node(sid="T-1", type="Team", name="Payments", sens=1), node(sid="S-1", type="Service", name="Checkout", sens=3),
                    edge(TEAM, SVC, rel="owns"))
    g, _ = project(events).graph()
    out = restrict_for_export(g)
    assert [n.name for n in out.graph.nodes] == ["Payments"] and out.graph.edges == [] and out.edges_dropped == 1


def test_run_once_reads_both_committed_topics_from_a_real_bus():
    reg = SchemaRegistry()
    register_commit_schemas(reg)
    bus = S3EventBus(FakeS3(), "b", reg, partitions=4)
    store = MemoryFabricStore()
    w = FabricWriter(store)
    for e in team_owns_service():
        w.handle(e)
    OutboxRelay(store, bus).drain()
    p = CommittedGraphProjector(VIEW, T)
    assert p.run_once(bus) == 3 and p.run_once(bus) == 0
    g, problems = p.graph()
    assert len(g.nodes) == 2 and len(g.edges) == 1 and problems == [] and p.watermark()["applied"] == 3
