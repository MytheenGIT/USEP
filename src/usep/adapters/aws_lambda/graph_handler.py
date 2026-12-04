"""AWS Lambda entry point for the graph stage: entity events in S3 -> knowledge graph (Graphify graph.json) in S3.

Trigger: SQS. The entity-event queue receives an S3 notification for every `bus/entity.*` object (the template's
NotificationConfiguration). Each invocation rebuilds the graph for the tenant from every entity event in the bucket,
so the result does not depend on which messages arrived together or in what order (the projection is idempotent).

Output, for every run, under `graph/<tenant>/`:
    runs/<UTC timestamp>/input.jsonl     the entity events the graph was built from (one JSON object per line)
    runs/<UTC timestamp>/graph.json      the owner view of the graph (Graphify format)
    runs/<UTC timestamp>/manifest.json   counts, the pins used, the trigger messages, and what could not be resolved
    latest/graph.json, latest/manifest.json   copies of the newest run

A message that fails is reported in `batchItemFailures`, so SQS retries only that message. After maxReceiveCount
it lands in the dead-letter queue. Credentials and the bucket come from the Lambda role and environment.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote_plus

logger = logging.getLogger(__name__)

_ENTITY_KEY = re.compile(r"^(?P<prefix>.+?)/(?P<topic>entity\.[a-z]+)/p\d+/[^/]+\.json$")


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise RuntimeError(f"environment variable {name} is required")
    return value


def _entity_keys_in(sqs_record: dict[str, Any]) -> list[str]:
    """The bus keys named by one SQS message (an S3 notification body)."""
    body = json.loads(sqs_record["body"])
    keys: list[str] = []
    for rec in body.get("Records", []):
        key = unquote_plus(rec["s3"]["object"]["key"])
        if _ENTITY_KEY.match(key):
            keys.append(key)
    return keys


def _all_entity_events(s3: Any, bucket: str, prefix: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            if _ENTITY_KEY.match(obj["Key"]):
                events.append(json.loads(s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()))
    return events


def _view(root: str, pins: list[str], allow_reference: bool) -> Any:
    from usep.ontology.bundle import OntologyBundle
    from usep.ontology.view import OntologyView

    bundle = OntologyBundle.load(root, [p.split("@")[0] for p in pins], allow_reference=allow_reference)
    return OntologyView(bundle, root)


def handler(event: dict[str, Any], context: Any = None, *, _s3: Any | None = None) -> dict[str, Any]:
    import boto3

    from usep.adapters.s3.ontology_snapshot import write_tenant_snapshot
    from usep.graph.adapters.graphify import to_graphify
    from usep.graph.entity_events import build_graph

    s3 = _s3 or boto3.client("s3")
    bucket = _env("USEP_BUS_BUCKET")
    tenant = _env("USEP_TENANT_ID")
    root = _env("USEP_ONTOLOGY_DIR", "ontology")
    pins = [p.strip() for p in _env("USEP_ONTOLOGY_PINS").split(",") if p.strip()]
    allow_reference = os.environ.get("USEP_ONTOLOGY_ALLOW_REFERENCE", "false").lower() == "true"
    store = os.environ.get("USEP_GRAPH_PREFIX", "graph")

    trigger_keys: list[str] = []
    failures: list[dict[str, str]] = []
    for rec in event.get("Records", []):
        try:
            trigger_keys.extend(_entity_keys_in(rec))
        except (KeyError, ValueError):
            logger.exception("graph.bad_message message_id=%s", rec.get("messageId"))
            failures.append({"itemIdentifier": rec["messageId"]})

    events = _all_entity_events(s3, bucket, "bus/entity.")  # keys are bus/entity.<domain>/p<NNN>/<id>.json
    view = _view(root, pins, allow_reference)
    eg = build_graph(view, tenant, events)
    doc = to_graphify(eg.result.graph)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    base = f"{store}/{tenant}"
    manifest = {
        "tenant_id": tenant,
        "generated_at": stamp,
        "pins": pins,
        "entity_events": len(events),
        "nodes": len(eg.result.graph.nodes),
        "edges": len(eg.result.graph.edges),
        "unresolved_edges": [{"reason": u.reason, "subject": u.subject} for u in eg.unresolved],
        "trigger_keys": sorted(set(trigger_keys)),
    }
    input_body = "".join(json.dumps(e, sort_keys=True) + "\n" for e in events).encode()
    graph_body = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode()
    manifest_body = (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode()

    for key, body in (
        (f"{base}/runs/{stamp}/input.jsonl", input_body),
        (f"{base}/runs/{stamp}/graph.json", graph_body),
        (f"{base}/runs/{stamp}/manifest.json", manifest_body),
        (f"{base}/latest/graph.json", graph_body),
        (f"{base}/latest/manifest.json", manifest_body),
    ):
        s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")

    # Stage D: one immutable snapshot for the tenant, under ontology/<tenant>/<stamp>/.
    snapshots = write_tenant_snapshot(s3, bucket, tenant, view, events, pins=pins, stamp=stamp)
    logger.info(
        "graph.built tenant=%s nodes=%d edges=%d run=%s snapshots=%d", tenant, manifest["nodes"], manifest["edges"],
        stamp, len(snapshots)
    )
    return {
        "batchItemFailures": failures,
        "run": stamp,
        "nodes": manifest["nodes"],
        "edges": manifest["edges"],
        "unresolved": len(eg.unresolved),
        "output_prefix": f"{base}/runs/{stamp}/",
        "snapshots": snapshots,
    }
