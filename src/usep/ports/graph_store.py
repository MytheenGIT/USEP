"""Port for the graph projection's store (a rebuildable projection; PostgreSQL stays the commit point, ADR-03).

The projector computes the graph from committed changes and pushes only the difference. A store keeps nodes and edges per
tenant, applies each call as one unit, and can read a tenant's graph back so a rebuild can be compared with the live graph
(contract tests: tests/graph/test_graph_store_contract.py). Every call carries the tenant: no call reaches across tenants (ADR-10).
"""
from __future__ import annotations

from typing import Protocol, Sequence

from usep.graph.model import GraphEdge, GraphNode, KnowledgeGraph


class GraphStore(Protocol):
    def upsert_nodes(self, tenant_id: str, nodes: Sequence[GraphNode]) -> None: ...

    def upsert_edges(self, tenant_id: str, edges: Sequence[GraphEdge]) -> None: ...

    def delete_edges(self, tenant_id: str, edge_ids: Sequence[str]) -> None: ...

    def delete_nodes(self, tenant_id: str, entity_ids: Sequence[str]) -> None:
        """Remove the nodes and every edge that touches them."""

    def read(self, tenant_id: str) -> KnowledgeGraph: ...
