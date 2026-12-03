"""The serving graph, projected from committed changes only (ADR-03, ADR-16, ADR-21; LLD 2.2, 3.5).

Input is what the outbox relay publishes after the fabric writer has committed: `commit.entity` and `commit.edge` events.
The winner rule, append-only history, retraction and edge linking have already happened in the writer, so this
projector never decides a value. It only applies each change in `row_version` order and drops what the ontology does
not allow. Compare `usep.graph.entity_events`, which reads uncommitted pipeline events and is a preview.

Rules:
- One tenant per projector. Events of another tenant are ignored and counted, never projected (ADR-10).
- A change applies only if its `row_version` is higher than the one held for that id. Duplicates and late events are
  `stale`. A retraction is kept as a tombstone, so an older event cannot bring the entity back; a later row version can.
- An edge is shown only when both ends are live nodes, its relationship is in the active ontology and the end concepts are
  allowed. Anything else is listed in `problems()` and not shown, so one bad edge never hides a good one.
- The graph is rebuildable: a fresh projector replaying the same events reaches the same graph.
- Sensitivity and access labels are copied from the committed labels. A node with no sensitivity or no `owners_only`
  answer fails closed in the export filter (`restrict_for_export`).

`sync(store)` pushes only the difference to a `GraphStore` (memory or Neo4j), so the store is written through the same checks, and
`publish_watermark(bus)` reports the position on `projection.watermark` (LLD 3.5).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from usep.fabric.model import COMMIT_EDGE_TOPIC, COMMIT_ENTITY_TOPIC
from usep.graph.model import GraphEdge, GraphNode, KnowledgeGraph
from usep.ontology.view import OntologyView
from usep.ports.event_bus import Event, EventBus, consume
from usep.ports.graph_store import GraphStore

GROUP = "graph-projector"
WATERMARK_TOPIC = "projection.watermark"                 # LLD 3.5 Table 10: key is tenant_id and store
WATERMARK_REQUIRED = ("store", "applied", "position")
APPLIED, STALE, IGNORED, REJECTED = "applied", "stale", "ignored", "rejected"
_NODE_COMMON = {"source_system", "source_id", "source_version", "valid_from", "recorded_at", "acl_ref", "name", "tenant_id",
                "domain", "sensitivity", "acl_state", "entity_id", "evidence_ref"}


@dataclass(frozen=True, slots=True)
class Problem:
    code: str          # pending | missing_node | unknown_concept | unknown_relationship | endpoint_type | bad_confidence
    subject: str
    message: str


@dataclass(slots=True)
class _Held:
    row_version: int
    payload: Mapping[str, Any] | None       # None is a tombstone (retracted)


@dataclass(slots=True)
class Counts:
    applied: int = 0
    stale: int = 0
    ignored: int = 0
    rejected: int = 0


class CommittedGraphProjector:
    def __init__(self, view: OntologyView, tenant_id: str, group: str = GROUP) -> None:
        self.view, self.tenant_id, self.group = view, tenant_id, group
        self._entities: dict[str, _Held] = {}
        self._edges: dict[str, _Held] = {}
        self.counts = Counts()
        self._last: dict[str, str] = {}                                # topic -> event id of the last event applied
        self._synced: KnowledgeGraph = KnowledgeGraph()                # what the last `sync` left in the store

    # ------------------------------------------------------------------ input
    def run_once(self, bus: EventBus, limit: int = 100) -> int:
        """Apply what is waiting on both committed-change topics, committing the offset after each event."""
        return sum(consume(bus, t, self.group, self.apply, limit) for t in (COMMIT_ENTITY_TOPIC, COMMIT_EDGE_TOPIC))

    def apply(self, event: Event) -> str:
        if event.tenant_id != self.tenant_id:
            self.counts.ignored += 1
            return IGNORED
        p = event.payload
        try:
            if event.topic == COMMIT_ENTITY_TOPIC:
                held, ident = self._entities, str(p["entity_id"])
            elif event.topic == COMMIT_EDGE_TOPIC:
                held, ident = self._edges, str(p["edge_id"])
            else:
                self.counts.rejected += 1
                return REJECTED
            version, change = int(p["row_version"]), str(p["change"])
            if change not in ("committed", "retracted"):
                raise ValueError(change)
        except (KeyError, TypeError, ValueError):
            self.counts.rejected += 1
            return REJECTED
        cur = held.get(ident)
        if cur is not None and version <= cur.row_version:
            self.counts.stale += 1
            return STALE
        held[ident] = _Held(version, None if change == "retracted" else dict(p))
        self._last[event.topic] = event.event_id
        self.counts.applied += 1
        return APPLIED

    # ------------------------------------------------------------------ output
    def graph(self) -> tuple[KnowledgeGraph, list[Problem]]:
        """The graph as committed so far, and every change that was held back and why."""
        problems: list[Problem] = []
        nodes: dict[str, GraphNode] = {}
        for ident, h in sorted(self._entities.items()):
            if h.payload is None:
                continue
            if h.payload.get("type") not in self.view.bundle.concepts:
                problems.append(Problem("unknown_concept", ident, f"{h.payload.get('type')} is not in the active ontology"))
                continue
            nodes[ident] = self._node(ident, h.payload)
        edges: dict[str, GraphEdge] = {}
        for ident, h in sorted(self._edges.items()):
            if h.payload is None:
                continue
            p = h.payload
            src, dst, rel = p.get("from_entity_id"), p.get("to_entity_id"), str(p.get("type"))
            subject = f"{src} -{rel}-> {dst}"
            if not src or not dst:
                problems.append(Problem("pending", ident, "an end is not committed yet; it joins the graph when the node commits"))
                continue
            gone = next((x for x in (src, dst) if x not in nodes), None)
            if gone:
                problems.append(Problem("missing_node", subject, f"no live node {gone} in this tenant's graph"))
                continue
            if rel not in self.view.relationship_rules:
                problems.append(Problem("unknown_relationship", subject, f"{rel} is not in the active ontology"))
                continue
            why = self.view.endpoint_ok(rel, nodes[src].concept, nodes[dst].concept)
            if why:
                problems.append(Problem("endpoint_type", subject, why))
                continue
            attrs = p.get("attributes") or {}
            score = attrs.get("confidence", 1.0)
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 1:
                problems.append(Problem("bad_confidence", subject, "confidence must be between 0 and 1"))
                continue
            edges[ident] = GraphEdge(src, dst, rel, "INFERRED" if score < 1 else "EXTRACTED", float(score), p.get("evidence_ref"),
                                     self.tenant_id, ident, attrs.get("source_system"), versions={"ontology": p.get("ontology")})
        g = KnowledgeGraph(sorted(nodes.values(), key=lambda n: n.entity_id),
                           sorted(edges.values(), key=lambda e: (e.source, e.relation, e.target)))
        return g, problems

    def sync(self, store: GraphStore) -> dict[str, int]:
        """Bring `store` to the current graph by writing only what changed since the last sync. Order: delete edges, delete
        nodes, write nodes, write edges, so the store never holds an edge without both ends."""
        g, _ = self.graph()
        old_n, new_n = {n.entity_id: n for n in self._synced.nodes}, {n.entity_id: n for n in g.nodes}
        old_e, new_e = {e.edge_id: e for e in self._synced.edges}, {e.edge_id: e for e in g.edges}
        gone_e = [i for i in old_e if i not in new_e]
        gone_n = [i for i in old_n if i not in new_n]
        up_n = [n for i, n in new_n.items() if old_n.get(i) != n]
        up_e = [e for i, e in new_e.items() if old_e.get(i) != e]
        if gone_e:
            store.delete_edges(self.tenant_id, gone_e)
        if gone_n:
            store.delete_nodes(self.tenant_id, gone_n)
        if up_n:
            store.upsert_nodes(self.tenant_id, up_n)
        if up_e:
            store.upsert_edges(self.tenant_id, up_e)
        self._synced = g
        return {"nodes_written": len(up_n), "edges_written": len(up_e), "nodes_deleted": len(gone_n), "edges_deleted": len(gone_e)}

    def publish_watermark(self, bus: EventBus, store_name: str = "graph") -> Event:
        """Report how far this projector has read, for freshness checks and the restore drill (LLD 3.5; HLD 10 Table 22)."""
        w = self.watermark()
        return bus.publish(WATERMARK_TOPIC, f"{self.tenant_id}|{store_name}", "projection.watermark", self.tenant_id,
                           {"store": store_name, "applied": w["applied"], "position": w["last_event_ids"]})

    def watermark(self) -> dict[str, Any]:
        """Where this projector is, for a `projection.watermark` event (LLD 3.5; not published here)."""
        return {"tenant_id": self.tenant_id, "store": "graph-memory", "last_event_ids": dict(self._last),
                "applied": self.counts.applied}

    # ------------------------------------------------------------------ helpers
    def _node(self, ident: str, p: Mapping[str, Any]) -> GraphNode:
        a, labels = dict(p.get("attributes") or {}), dict(p.get("labels") or {})
        owners_only = labels.get("owners_only")
        if owners_only is None:
            owners_only = labels.get("acl_state") in (None, "unknown", "stale")       # unknown permissions: owners only (HLD 5.4)
        sens = labels.get("sensitivity")
        return GraphNode(
            entity_id=ident, concept=str(p["type"]), name=str(a.get("name") or ""),
            attributes={k: v for k, v in sorted(a.items()) if k not in _NODE_COMMON},
            source_system=a.get("source_system"), source_id=a.get("source_id"), tenant_id=self.tenant_id,
            labels=tuple(x for x in (p.get("domain"),) if x),
            provenance={k: v for k, v in {"source_version": p.get("source_version"), "evidence_ref": p.get("evidence_ref"),
                                          "row_version": p.get("row_version")}.items() if v},
            versions={"ontology": p.get("ontology"), "ontology_version": self.view.bundle.pins.core_version},
            valid_from=p.get("valid_from"), sensitivity=int(sens) if sens is not None else None,
            acl_ref=a.get("acl_ref"), owners_only=bool(owners_only))
