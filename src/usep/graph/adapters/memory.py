"""In-memory graph store: the reference behaviour every adapter must match, and the store for tests and the local profile."""
from __future__ import annotations

from typing import Sequence

from usep.graph.model import GraphEdge, GraphNode, KnowledgeGraph


class MemoryGraphStore:
    def __init__(self) -> None:
        self._nodes: dict[tuple[str, str], GraphNode] = {}
        self._edges: dict[tuple[str, str], GraphEdge] = {}

    def upsert_nodes(self, tenant_id: str, nodes: Sequence[GraphNode]) -> None:
        for n in nodes:
            self._check(tenant_id, n.tenant_id)
        for n in nodes:
            self._nodes[(tenant_id, n.entity_id)] = n

    def upsert_edges(self, tenant_id: str, edges: Sequence[GraphEdge]) -> None:
        for e in edges:
            self._check(tenant_id, e.tenant_id)
            for end in (e.source, e.target):
                if (tenant_id, end) not in self._nodes:
                    raise ValueError(f"edge {e.edge_id}: no node {end} for this tenant")
        for e in edges:
            self._edges[(tenant_id, e.edge_id or "")] = e

    def delete_edges(self, tenant_id: str, edge_ids: Sequence[str]) -> None:
        for i in edge_ids:
            self._edges.pop((tenant_id, i), None)

    def delete_nodes(self, tenant_id: str, entity_ids: Sequence[str]) -> None:
        gone = set(entity_ids)
        for i in gone:
            self._nodes.pop((tenant_id, i), None)
        for k, e in list(self._edges.items()):
            if k[0] == tenant_id and (e.source in gone or e.target in gone):
                del self._edges[k]

    def read(self, tenant_id: str) -> KnowledgeGraph:
        nodes = sorted((n for (t, _), n in self._nodes.items() if t == tenant_id), key=lambda n: n.entity_id)
        edges = sorted((e for (t, _), e in self._edges.items() if t == tenant_id), key=lambda e: (e.source, e.relation, e.target))
        return KnowledgeGraph(nodes, edges)

    @staticmethod
    def _check(call_tenant: str, item_tenant: str | None) -> None:
        if item_tenant != call_tenant:
            raise ValueError("item belongs to another tenant than the call")
