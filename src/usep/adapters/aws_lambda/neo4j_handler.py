"""AWS Lambda entry point: ontology snapshot in S3 -> Neo4j (the tenant's graph is replaced by the latest snapshot).

Trigger: S3 notifies a queue on `ontology/<tenant>/<stamp>/manifest.json` (the manifest is written last, so the
snapshot is complete when the event fires). Each SQS message body is an S3 notification.

Per message:
  * the key must be ontology/<tenant>/<stamp>/manifest.json, otherwise the message is skipped;
  * only the newest stamp of the tenant is loaded (latest only); an older snapshot is skipped as superseded;
  * entities.jsonl and edges.jsonl are read and checked against the manifest (sha256 and byte count) before loading;
  * a failure is reported in batchItemFailures, so only that message is retried; after maxReceiveCount it goes to the DLQ.
The S3 snapshot is the source of truth. A failed Neo4j load does not change it; the message is retried later.

Config (environment): USEP_BUS_BUCKET, NEO4J_URI (bolt://host:7687), NEO4J_USER (neo4j), NEO4J_PASSWORD (from a secret
in deployment; never written into a file by this code).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from typing import Any
from urllib.parse import unquote_plus

logger = logging.getLogger(__name__)
KEY = re.compile(r"^ontology/(?P<tenant>[^/]+)/(?P<stamp>[^/]+)/manifest\.json$")


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        raise RuntimeError(f"missing environment variable {name}")
    return value


def _s3_records(body: str) -> list[tuple[str, str]]:
    """(bucket, key) pairs in an S3 notification body. The test event (s3:TestEvent) has none."""
    doc = json.loads(body)
    out = []
    for rec in doc.get("Records", []):
        s3 = rec.get("s3") or {}
        out.append((s3["bucket"]["name"], unquote_plus(s3["object"]["key"])))
    return out


def _read_checked(s3: Any, bucket: str, folder: str, manifest: dict[str, Any], name: str) -> bytes:
    meta = manifest["files"][name]
    body = s3.get_object(Bucket=bucket, Key=f"{folder}/{name}")["Body"].read()
    if len(body) != meta["bytes"] or hashlib.sha256(body).hexdigest() != meta["sha256"]:
        raise ValueError(f"{folder}/{name} does not match its manifest")
    return body


def _latest_stamp(s3: Any, bucket: str, tenant: str) -> str | None:
    stamps = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"ontology/{tenant}/", Delimiter="/"):
        for cp in page.get("CommonPrefixes", []):
            stamps.append(cp["Prefix"].rstrip("/").rsplit("/", 1)[1])
    return max(stamps) if stamps else None  # the stamp format sorts by time


def _open_driver(injected: Any | None) -> Any:
    if injected is not None:
        return injected
    from neo4j import (
        GraphDatabase,  # the 'neo4j' extra; imported here so the rest of the package does not need it
    )

    return GraphDatabase.driver(_env("NEO4J_URI", "bolt://localhost:7687"),
                                auth=(os.environ.get("NEO4J_USER", "neo4j"), _env("NEO4J_PASSWORD")))


def handler(event: dict[str, Any], context: Any = None, *, _s3: Any | None = None, _driver: Any | None = None) -> dict[str, Any]:
    import boto3

    from usep.graph.adapters.neo4j.loader import read_jsonl, replace_snapshot

    s3 = _s3 or boto3.client("s3")
    expected_tenant = os.environ.get("USEP_TENANT_ID")
    failures: list[dict[str, str]] = []
    loaded: list[str] = []
    skipped: list[str] = []
    driver = None
    try:
        for rec in event.get("Records", []):
            message_id = rec.get("messageId", "")
            try:
                for bucket, key in _s3_records(rec["body"]):
                    m = KEY.match(key)
                    if not m:
                        skipped.append(key)
                        continue
                    tenant, stamp = m["tenant"], m["stamp"]
                    if expected_tenant and tenant != expected_tenant:
                        skipped.append(key)
                        continue
                    latest = _latest_stamp(s3, bucket, tenant)
                    if stamp != latest:
                        skipped.append(f"{key} (superseded by {latest})")
                        continue
                    folder = key.rsplit("/", 1)[0]
                    manifest = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
                    entities = read_jsonl(_read_checked(s3, bucket, folder, manifest, "entities.jsonl").decode())
                    edges = read_jsonl(_read_checked(s3, bucket, folder, manifest, "edges.jsonl").decode())
                    driver = driver or _open_driver(_driver)
                    with driver.session(database="neo4j") as session:
                        counts = replace_snapshot(session, tenant, entities, edges)
                    loaded.append(f"{folder} {counts}")
                    logger.info("neo4j.loaded folder=%s nodes=%d relationships=%d", folder, counts["nodes"],
                                counts["relationships"])
            except Exception:
                logger.exception("neo4j.load_failed message_id=%s", message_id)
                failures.append({"itemIdentifier": message_id})
    finally:
        if driver is not None and _driver is None:
            driver.close()
    return {"batchItemFailures": failures, "loaded": loaded, "skipped": skipped}
