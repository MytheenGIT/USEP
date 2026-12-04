"""Load one ontology snapshot (entities.jsonl, edges.jsonl) into Neo4j, replacing the tenant's graph.

Used by the Neo4j Lambda (usep.adapters.aws_lambda.neo4j_handler) and by scripts/neo4j_load.py. The driver is injected:
this module imports no driver. `session` is a neo4j session (anything with run(cypher, **params)).

Rules:
- Replace, not add: after a load, the tenant's nodes and relationships are exactly the snapshot's (stale ones are deleted).
- Every statement filters on tenant_id; nodes are unique on (tenant_id, entity_id); relationships on (tenant_id, edge_id).
- Labels and relationship types cannot be parameters in Cypher, so they are checked against a strict identifier pattern
  before they are written into the text. Values are always parameters.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from usep.graph.adapters.neo4j.store import schema_statements

IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


def _ident(name: str) -> str:
    if not IDENT.match(name or ""):
        raise ValueError(f"not a safe label or relationship type: {name!r}")
    return name


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines; '#' starts a comment. Values may be quoted. No dependency needed."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def read_jsonl(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def node_row(e: dict[str, Any]) -> dict[str, Any]:
    m = e.get("metadata") or {}
    prov = m.get("provenance") or {}
    return {"entity_id": e["id"], "tenant_id": m.get("tenant_id"), "concept": e["type"], "name": e.get("label") or "",
            "source_system": prov.get("source_type"), "source_id": e.get("source_location"),
            "sensitivity": m.get("sensitivity"), "owners_only": bool(m.get("owners_only")),
            "valid_from": m.get("valid_from"),
            "attributes_json": json.dumps({k: v for k, v in m.items() if k not in ("provenance", "versions")},
                                          sort_keys=True),
            "provenance_json": json.dumps(prov, sort_keys=True),
            "versions_json": json.dumps(m.get("versions") or {}, sort_keys=True)}


def edge_row(ed: dict[str, Any]) -> dict[str, Any]:
    m = ed.get("metadata") or {}
    return {"source": ed["source"], "target": ed["target"], "relation": ed["relation"], "edge_id": m.get("edge_id"),
            "tenant_id": m.get("tenant_id"), "confidence": ed.get("confidence"), "weight": ed.get("confidence_score"),
            "evidence_ref": ed.get("source_location"), "source_system": m.get("source_system"),
            "versions_json": json.dumps(m.get("versions") or {}, sort_keys=True)}


def replace_snapshot(session: Any, tenant_id: str, entities: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, int]:
    """Make the tenant's graph equal to the snapshot. Returns the counts written."""
    for stmt in schema_statements():
        session.run(stmt)
    nodes = [node_row(e) for e in entities]
    rels = [edge_row(ed) for ed in edges]
    if any(n["tenant_id"] != tenant_id for n in nodes) or any(r["tenant_id"] != tenant_id for r in rels):
        raise ValueError("snapshot holds rows of another tenant than the one it was read for")

    # 1. Remove what the snapshot no longer has (relationships first, then nodes with their remaining relationships).
    session.run("MATCH ()-[r {tenant_id: $t}]->() WHERE NOT r.edge_id IN $ids DELETE r",
                t=tenant_id, ids=[r["edge_id"] for r in rels])
    session.run("MATCH (n:Entity {tenant_id: $t}) WHERE NOT n.entity_id IN $ids DETACH DELETE n",
                t=tenant_id, ids=[n["entity_id"] for n in nodes])

    # 2. Write the snapshot. MERGE on the key, so a repeated load changes nothing.
    by_label: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        by_label.setdefault(_ident(n["concept"]), []).append(n)
    for label, rows in by_label.items():
        session.run(f"UNWIND $rows AS row MERGE (n:Entity {{tenant_id: row.tenant_id, entity_id: row.entity_id}}) "
                    f"SET n += row, n:{label}", rows=rows)
    by_rel: dict[str, list[dict[str, Any]]] = {}
    for r in rels:
        by_rel.setdefault(_ident(r["relation"]), []).append(r)
    for rel, rows in by_rel.items():
        session.run(f"UNWIND $rows AS row "
                    f"MATCH (a:Entity {{tenant_id: row.tenant_id, entity_id: row.source}}), "
                    f"(b:Entity {{tenant_id: row.tenant_id, entity_id: row.target}}) "
                    f"MERGE (a)-[x:{rel} {{tenant_id: row.tenant_id, edge_id: row.edge_id}}]->(b) SET x += row",
                    rows=rows)
    return {"nodes": len(nodes), "relationships": len(rels)}


def counts(session: Any, tenant_id: str) -> dict[str, int]:
    n = session.run("MATCH (n:Entity {tenant_id: $t}) RETURN count(n) AS c", t=tenant_id).single()["c"]
    r = session.run("MATCH ()-[x {tenant_id: $t}]->() RETURN count(x) AS c", t=tenant_id).single()["c"]
    return {"nodes": n, "relationships": r}
