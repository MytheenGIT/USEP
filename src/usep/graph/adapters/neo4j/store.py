"""Neo4j graph store (LLD 3.3 property graph). Neo4j-specific, so it lives in an adapter; the driver is injected.

Statements only: this module imports no driver. `driver` is a `neo4j.Driver` (or anything with `session(database=...)` whose
session has `run(cypher, **params)`). Rules the statements follow:
- Every statement filters on `tenant_id` (ADR-10), and nodes are unique on (tenant_id, entity_id) (LLD 3.3 indexes).
- Values are always parameters. A label or relationship type cannot be a parameter in Cypher, so it is checked against a
  strict identifier pattern before it is written into the text; the projector only passes ontology concept and relationship ids.
- Writes are MERGE on the key, so a replay changes nothing. Node properties are flat; nested data goes in `*_json` strings.
`schema_statements()` returns the constraint and index statements to run once per database (full-text on name and summary, range on
validity times, LLD 3.3). Never run against a real Neo4j yet: tests/graph/test_neo4j_statements.py checks the statements only.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any, Mapping, Sequence

from usep.graph.model import GraphEdge, GraphNode, KnowledgeGraph

_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


def _ident(name: str) -> str:
    if not _IDENT.match(name or ""):
        raise ValueError(f"not a safe label or relationship type: {name!r}")
    return name


def schema_statements() -> list[str]:
    return [
        "CREATE CONSTRAINT entity_key IF NOT EXISTS FOR (n:Entity) REQUIRE (n.tenant_id, n.entity_id) IS UNIQUE",
        "CREATE INDEX entity_valid_from IF NOT EXISTS FOR (n:Entity) ON (n.valid_from)",
        "CREATE FULLTEXT INDEX entity_text IF NOT EXISTS FOR (n:Entity) ON EACH [n.name, n.summary]",
    ]


def node_props(n: GraphNode) -> dict[str, Any]:
    return {"entity_id": n.entity_id, "tenant_id": n.tenant_id, "concept": n.concept, "name": n.name,
            "source_system": n.source_system, "source_id": n.source_id, "sensitivity": n.sensitivity,
            "owners_only": n.owners_only, "acl_ref": n.acl_ref, "valid_from": n.valid_from, "valid_to": n.valid_to,
            "labels_json": json.dumps(list(n.labels)),
            "attributes_json": json.dumps(dict(n.attributes), sort_keys=True, default=str),
            "provenance_json": json.dumps(dict(n.provenance), sort_keys=True, default=str),
            "versions_json": json.dumps(dict(n.versions), sort_keys=True, default=str)}


def edge_props(e: GraphEdge) -> dict[str, Any]:
    return {"edge_id": e.edge_id, "tenant_id": e.tenant_id, "confidence": e.confidence, "weight": e.confidence_score,
            "evidence_ref": e.evidence_ref, "source_system": e.source_system, "valid_from": e.valid_from,
            "valid_to": e.valid_to, "versions_json": json.dumps(dict(e.versions), sort_keys=True, default=str)}


class Neo4jGraphStore:
    def __init__(self, driver: Any, database: str = "neo4j") -> None:
        self._driver, self._db = driver, database

    def _run(self, statements: Sequence[tuple[str, Mapping[str, Any]]]) -> list[list[Mapping[str, Any]]]:
        out = []
        with self._driver.session(database=self._db) as s:
            for cypher, params in statements:
                out.append([dict(r) for r in s.run(cypher, **params)])
        return out

    # ---- writes ------------------------------------------------------------------------------------
    def upsert_nodes(self, tenant_id: str, nodes: Sequence[GraphNode]) -> None:
        by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for n in nodes:
            if n.tenant_id != tenant_id:
                raise ValueError("item belongs to another tenant than the call")
            by_label[_ident(n.concept)].append(node_props(n))
        self._run([(f"UNWIND $rows AS row MERGE (n:Entity {{tenant_id: $t, entity_id: row.entity_id}}) "
                    f"SET n += row, n:{label}", {"t": tenant_id, "rows": rows}) for label, rows in by_label.items()])

    def upsert_edges(self, tenant_id: str, edges: Sequence[GraphEdge]) -> None:
        by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in edges:
            if e.tenant_id != tenant_id:
                raise ValueError("item belongs to another tenant than the call")
            by_type[_ident(e.relation)].append({"source": e.source, "target": e.target, "props": edge_props(e)})
        self._run([(f"UNWIND $rows AS row "
                    f"MATCH (a:Entity {{tenant_id: $t, entity_id: row.source}}), (b:Entity {{tenant_id: $t, entity_id: row.target}}) "
                    f"MERGE (a)-[r:{rel} {{tenant_id: $t, edge_id: row.props.edge_id}}]->(b) SET r += row.props",
                    {"t": tenant_id, "rows": rows}) for rel, rows in by_type.items()])

    def delete_edges(self, tenant_id: str, edge_ids: Sequence[str]) -> None:
        if edge_ids:
            self._run([("MATCH (:Entity {tenant_id: $t})-[r {tenant_id: $t}]->(:Entity {tenant_id: $t}) "
                        "WHERE r.edge_id IN $ids DELETE r", {"t": tenant_id, "ids": list(edge_ids)})])

    def delete_nodes(self, tenant_id: str, entity_ids: Sequence[str]) -> None:
        if entity_ids:
            self._run([("MATCH (n:Entity {tenant_id: $t}) WHERE n.entity_id IN $ids DETACH DELETE n",
                        {"t": tenant_id, "ids": list(entity_ids)})])

    # ---- read --------------------------------------------------------------------------------------
    def read(self, tenant_id: str) -> KnowledgeGraph:
        nodes_rows, edges_rows = self._run([
            ("MATCH (n:Entity {tenant_id: $t}) RETURN properties(n) AS p ORDER BY n.entity_id", {"t": tenant_id}),
            ("MATCH (a:Entity {tenant_id: $t})-[r {tenant_id: $t}]->(b:Entity {tenant_id: $t}) "
             "RETURN a.entity_id AS source, b.entity_id AS target, type(r) AS relation, properties(r) AS p", {"t": tenant_id})])
        nodes = [GraphNode(entity_id=p["entity_id"], concept=p["concept"], name=p.get("name") or "",
                           attributes=json.loads(p.get("attributes_json") or "{}"), source_system=p.get("source_system"),
                           source_id=p.get("source_id"), tenant_id=p["tenant_id"],
                           labels=tuple(json.loads(p.get("labels_json") or "[]")),
                           provenance=json.loads(p.get("provenance_json") or "{}"),
                           versions=json.loads(p.get("versions_json") or "{}"), valid_from=p.get("valid_from"),
                           valid_to=p.get("valid_to"), sensitivity=p.get("sensitivity"), acl_ref=p.get("acl_ref"),
                           owners_only=p.get("owners_only"))
                 for p in (r["p"] for r in nodes_rows)]
        edges = [GraphEdge(r["source"], r["target"], r["relation"], r["p"].get("confidence", "EXTRACTED"),
                           r["p"].get("weight", 1.0), r["p"].get("evidence_ref"), r["p"]["tenant_id"], r["p"]["edge_id"],
                           r["p"].get("source_system"), r["p"].get("valid_from"), r["p"].get("valid_to"),
                           json.loads(r["p"].get("versions_json") or "{}"))
                 for r in edges_rows]
        return KnowledgeGraph(sorted(nodes, key=lambda n: n.entity_id),
                              sorted(edges, key=lambda e: (e.source, e.relation, e.target)))
