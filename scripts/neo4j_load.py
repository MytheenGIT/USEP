#!/usr/bin/env python3
"""Load an ontology snapshot into Neo4j by hand (the same load the Lambda does). Development use.

    python scripts/neo4j_load.py [snapshot_dir]       # default: output/ontology/snapshot
    python scripts/neo4j_load.py --check               # counts only, no writes

Settings come from .env in the project root (NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD) unless already set in the shell.
.env is git-ignored. The load replaces the tenant's graph with the snapshot, as the Lambda does.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from usep.graph.adapters.neo4j.loader import counts, read_env_file, read_jsonl, replace_snapshot  # noqa: E402

LOCAL_TENANT = "00000000-0000-4000-8000-000000000001"  # the local flow's tenant (scripts/ontology_local.py)


def load_settings() -> None:
    for key, value in read_env_file(ROOT / ".env").items():
        os.environ.setdefault(key, value)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot", nargs="?", default=str(ROOT / "output/ontology/snapshot"))
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    load_settings()
    if not os.environ.get("NEO4J_PASSWORD"):
        print("NEO4J_PASSWORD is not set (add it to .env)", file=sys.stderr)  # noqa: T201
        return 2
    from neo4j import GraphDatabase  # the 'neo4j' extra

    snap = Path(args.snapshot)
    manifest_tenant = None
    driver = GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
                                  auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    try:
        with driver.session(database="neo4j") as session:
            if not args.check:
                entities = read_jsonl((snap / "entities.jsonl").read_text())
                edges = read_jsonl((snap / "edges.jsonl").read_text())
                manifest_tenant = entities[0]["metadata"]["tenant_id"] if entities else None
                result = replace_snapshot(session, manifest_tenant, entities, edges)
                print(f"written: {result}")  # noqa: T201
            tenant = manifest_tenant or os.environ.get("USEP_TENANT_ID", LOCAL_TENANT)
            print(f"tenant {tenant}: {counts(session, tenant)}")  # noqa: T201
            for rec in session.run("MATCH (c:Change)-[:implements]->(q:Requirement) "
                                   "RETURN c.name AS subtask, q.name AS story LIMIT 3"):
                print(f"  {rec['subtask']}  --implements-->  {rec['story']}")  # noqa: T201
    finally:
        driver.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
