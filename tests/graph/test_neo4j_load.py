"""Snapshot -> Neo4j: replace logic, the Lambda handler (newest snapshot only, checksums), and a live check.

The fake driver records the Cypher it is given, so the first tests need no server. The live test runs only when
NEO4J_PASSWORD is set (for example in .env) and a Neo4j is listening at NEO4J_URI."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src")]

from usep.adapters.aws_lambda import neo4j_handler  # noqa: E402
from usep.graph.adapters.neo4j import loader  # noqa: E402

TENANT = "00000000-0000-4000-8000-000000000001"
BUCKET = "usep-test-neo4j-bucket"


def entity(eid: str, concept: str, name: str) -> dict:
    return {"id": eid, "type": concept, "label": name, "source_location": eid.upper(),
            "metadata": {"tenant_id": TENANT, "owners_only": False, "sensitivity": 1,
                         "provenance": {"source_type": "jira"}, "versions": {}}}


def edge(source: str, target: str, edge_id: str) -> dict:
    return {"source": source, "target": target, "relation": "implements", "confidence": "EXTRACTED",
            "confidence_score": 1.0, "source_location": "usep://graph",
            "metadata": {"edge_id": edge_id, "tenant_id": TENANT, "source_system": "jira", "versions": {}}}


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def single(self):
        return self._rows[0]

    def __iter__(self):
        return iter(self._rows)


class FakeSession:
    def __init__(self, log):
        self.log = log

    def run(self, cypher, **params):
        self.log.append((cypher, params))
        return FakeResult([{"c": 0}])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeDriver:
    def __init__(self):
        self.log: list = []

    def session(self, database=None):
        return FakeSession(self.log)

    def close(self):
        pass


def test_replace_deletes_stale_rows_then_merges_the_snapshot():
    drv = FakeDriver()
    ents = [entity("a", "Change", "one"), entity("b", "Requirement", "two")]
    eds = [edge("a", "b", "e1")]
    with drv.session() as s:
        counts = loader.replace_snapshot(s, TENANT, ents, eds)
    assert counts == {"nodes": 2, "relationships": 1}
    texts = [c for c, _ in drv.log]
    # the two delete statements come before any MERGE, so the graph is replaced, not added to
    first_merge = next(i for i, t in enumerate(texts) if "MERGE" in t)
    assert any("DETACH DELETE" in t for t in texts[:first_merge])
    assert any("DELETE r" in t for t in texts[:first_merge])
    assert any("n:Change" in t and "MERGE" in t for t in texts)
    assert any("[x:implements" in t and "MERGE" in t for t in texts)
    # every statement carries the tenant as a parameter, never as text
    assert all(TENANT not in t for t in texts)


def test_only_safe_labels_and_relationship_types_are_written():
    drv = FakeDriver()
    with drv.session() as s, pytest.raises(ValueError):
        loader.replace_snapshot(s, TENANT, [entity("a", "Change) DETACH DELETE n //", "x")], [])


def test_a_row_of_another_tenant_is_refused():
    drv = FakeDriver()
    other = entity("a", "Change", "one")
    other["metadata"]["tenant_id"] = "00000000-0000-4000-8000-000000000099"
    with drv.session() as s, pytest.raises(ValueError):
        loader.replace_snapshot(s, TENANT, [other], [])


def test_env_file_is_read_without_a_dependency(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# comment\nNEO4J_URI=bolt://h:7687\nNEO4J_PASSWORD="p w"\n\nBAD LINE\n')
    assert loader.read_env_file(env) == {"NEO4J_URI": "bolt://h:7687", "NEO4J_PASSWORD": "p w"}
    assert loader.read_env_file(tmp_path / "missing") == {}


# ---- the Lambda handler, under moto ------------------------------------------------------------------

@pytest.fixture
def s3(monkeypatch):
    import boto3
    from moto import mock_aws

    for k, v in (("AWS_ACCESS_KEY_ID", "test"), ("AWS_SECRET_ACCESS_KEY", "test"), ("AWS_DEFAULT_REGION", "ap-south-1")):
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("USEP_TENANT_ID", TENANT)
    with mock_aws():
        client = boto3.client("s3", region_name="ap-south-1")
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
        yield client


def put_snapshot(s3, stamp: str, entities: list[dict], edges: list[dict], corrupt: bool = False) -> None:
    files = {"entities.jsonl": "".join(json.dumps(e) + "\n" for e in entities).encode(),
             "edges.jsonl": "".join(json.dumps(e) + "\n" for e in edges).encode()}
    manifest = {"tenant_id": TENANT, "files": {n: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
                                                 for n, b in files.items()}}
    for n, b in files.items():
        s3.put_object(Bucket=BUCKET, Key=f"ontology/{TENANT}/{stamp}/{n}", Body=b + (b"X" if corrupt and n == "edges.jsonl" else b""))
    s3.put_object(Bucket=BUCKET, Key=f"ontology/{TENANT}/{stamp}/manifest.json", Body=json.dumps(manifest).encode())


def sqs_event(key: str, message_id: str = "m1") -> dict:
    body = json.dumps({"Records": [{"s3": {"bucket": {"name": BUCKET}, "object": {"key": key}}}]})
    return {"Records": [{"messageId": message_id, "body": body}]}


def test_handler_loads_the_newest_snapshot_only(s3):
    put_snapshot(s3, "20260101T000000000000Z", [entity("old", "Change", "old")], [])
    put_snapshot(s3, "20260102T000000000000Z", [entity("a", "Change", "one"), entity("b", "Requirement", "two")],
                 [edge("a", "b", "e1")])
    drv = FakeDriver()
    old = neo4j_handler.handler(sqs_event(f"ontology/{TENANT}/20260101T000000000000Z/manifest.json"), _s3=s3, _driver=drv)
    assert old["loaded"] == [] and "superseded" in old["skipped"][0]
    new = neo4j_handler.handler(sqs_event(f"ontology/{TENANT}/20260102T000000000000Z/manifest.json"), _s3=s3, _driver=drv)
    assert new["batchItemFailures"] == [] and len(new["loaded"]) == 1
    assert any("MERGE" in c for c, _ in drv.log)


def test_a_snapshot_that_does_not_match_its_manifest_is_a_failure_not_a_load(s3):
    put_snapshot(s3, "20260103T000000000000Z", [entity("a", "Change", "one")], [edge("a", "a", "e1")], corrupt=True)
    drv = FakeDriver()
    out = neo4j_handler.handler(sqs_event(f"ontology/{TENANT}/20260103T000000000000Z/manifest.json", "m9"), _s3=s3, _driver=drv)
    assert out["batchItemFailures"] == [{"itemIdentifier": "m9"}]
    assert drv.log == []  # nothing written to Neo4j


def test_other_keys_are_skipped(s3):
    drv = FakeDriver()
    out = neo4j_handler.handler(sqs_event("bus/entity.product/p001/x.json"), _s3=s3, _driver=drv)
    assert out == {"batchItemFailures": [], "loaded": [], "skipped": ["bus/entity.product/p001/x.json"]}


# ---- live: only when a server is configured ----------------------------------------------------------

@pytest.mark.skipif(not os.environ.get("NEO4J_PASSWORD"), reason="NEO4J_PASSWORD not set (see .env)")
def test_live_load_into_a_local_neo4j_is_repeatable():
    from neo4j import GraphDatabase

    drv = GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
                               auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    tenant = "live-test-tenant"
    ents = [dict(entity("live-a", "Change", "one"), metadata={**entity("x", "Change", "")["metadata"], "tenant_id": tenant}),
            dict(entity("live-b", "Requirement", "two"), metadata={**entity("x", "Requirement", "")["metadata"], "tenant_id": tenant})]
    eds = [dict(edge("live-a", "live-b", "live-e1"), metadata={"edge_id": "live-e1", "tenant_id": tenant, "versions": {}})]
    try:
        with drv.session(database="neo4j") as s:
            loader.replace_snapshot(s, tenant, ents, eds)
            first = loader.counts(s, tenant)
            loader.replace_snapshot(s, tenant, ents, eds)
            second = loader.counts(s, tenant)
            loader.replace_snapshot(s, tenant, ents[:1], [])
            shrunk = loader.counts(s, tenant)
        assert first == second == {"nodes": 2, "relationships": 1}
        assert shrunk == {"nodes": 1, "relationships": 0}
    finally:
        with drv.session(database="neo4j") as s:
            loader.replace_snapshot(s, tenant, [], [])
        drv.close()
