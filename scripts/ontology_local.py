#!/usr/bin/env python3
"""Run the ontology flow against local S3 and a local SQS queue (ADR-19 path, no AWS).

    python scripts/ontology_local.py reset      # empty the bucket and purge the queues (local testing only)
    python scripts/ontology_local.py setup      # bucket, queue and dead-letter queue
    python scripts/ontology_local.py land       # stand-in connector output -> raw snapshots and raw.* events in S3
    python scripts/ontology_local.py normalize  # stand-in normalize output -> normalize_id/<tenant>/<normalize_id>/*.json
    python scripts/ontology_local.py announce   # one SQS message per raw.* event object (the S3 notification shape)
    python scripts/ontology_local.py work       # drain the queue through the existing pipeline handler (SQS mode)
    python scripts/ontology_local.py graph      # entity events -> knowledge graph (graph.json) under output/ontology
    python scripts/ontology_local.py status     # queue depths and the outputs written under the bucket

Endpoints (defaults): S3 http://127.0.0.1:4566 (a moto server), SQS http://127.0.0.1:9324 (ElasticMQ).
Credentials are dummy values; both local servers accept any.

The connectors' real output is not produced here: `land` writes the dummy payloads from scripts/sample_data/dummy.json
through the same writer and publisher the connectors use. Real sources are a separate step (see the plan).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "services" / "connectors")]

# Empty means the AWS default endpoint (used by the tests under moto).
S3_ENDPOINT = os.environ.get("USEP_LOCAL_S3_ENDPOINT", "http://127.0.0.1:4566") or None
SQS_ENDPOINT = os.environ.get("USEP_LOCAL_SQS_ENDPOINT", "http://127.0.0.1:9324") or None
BUCKET = os.environ.get("USEP_BUS_BUCKET", "usep-ontology-local")
QUEUE, DLQ = "usep-bus-raw", "usep-bus-raw-dlq"
TENANT = "00000000-0000-4000-8000-000000000001"
NORMALIZE_ID = "normalize-local"   # one normalize batch for the local runs; the real id comes from the connector
PINS = ["app.app-reference@0.1.0", "org.org-reference@0.1.0", "project.project-reference@0.1.0"]
MAX_RECEIVES = 5


def s3_client() -> Any:
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name="ap-south-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def sqs_client() -> Any:
    import boto3

    return boto3.client(
        "sqs",
        endpoint_url=SQS_ENDPOINT,
        region_name="ap-south-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def setup() -> None:
    s3 = s3_client()
    with contextlib.suppress(s3.exceptions.BucketAlreadyOwnedByYou):
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
    sqs = sqs_client()
    dlq = sqs.create_queue(QueueName=DLQ)["QueueUrl"]
    dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sqs.create_queue(
        QueueName=QUEUE,
        Attributes={
            "RedrivePolicy": json.dumps(
                {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": str(MAX_RECEIVES)}
            ),
            "VisibilityTimeout": "60",
        },
    )
    print(f"bucket {BUCKET}, queue {QUEUE}, dead-letter {DLQ} (after {MAX_RECEIVES} receives)")  # noqa: T201


def _env_for_pipeline() -> None:
    if S3_ENDPOINT:
        os.environ["AWS_ENDPOINT_URL"] = S3_ENDPOINT  # the handler's own boto3 S3 client uses this
    os.environ.update(
        {
            "AWS_ACCESS_KEY_ID": "test",
            "AWS_SECRET_ACCESS_KEY": "test",
            "AWS_DEFAULT_REGION": "ap-south-1",
            "USEP_BUS_BUCKET": BUCKET,
            "USEP_BUS_PARTITIONS": "4",
            "USEP_TENANT_ID": TENANT,
            "USEP_REPO_HOSTS": "gitlab.example.com",
            "USEP_ONTOLOGY_PINS": ",".join(PINS),
            # The shipped packs are reference-only placeholders; the demo allows them too (local runs only).
            "USEP_ONTOLOGY_ALLOW_REFERENCE": "true",
            "USEP_ONTOLOGY_DIR": str(ROOT / "ontology"),
            "USEP_POLICY_DIR": str(ROOT / "config" / "runtime"),
            "USEP_SOURCES_FILE": str(ROOT / "config" / "sources.yaml"),
        }
    )


def reset() -> None:
    """Empty the bucket and purge the queues, so a run starts from nothing (local testing only)."""
    s3 = s3_client()
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
        objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
        if objs:
            s3.delete_objects(Bucket=BUCKET, Delete={"Objects": objs})
    sqs = sqs_client()
    for name in (QUEUE, DLQ):
        sqs.purge_queue(QueueUrl=sqs.get_queue_url(QueueName=name)["QueueUrl"])
    print("reset: bucket emptied, queues purged")  # noqa: T201


def land() -> None:
    from common.checksum import payload_checksum
    from common.interfaces.raw_event_publisher import RawEvent
    from common.s3.raw_event_publisher import S3RawEventPublisher
    from common.s3.raw_payload_writer import S3RawPayloadWriter

    data = {
        k: v
        for k, v in json.loads((ROOT / "scripts/sample_data/dummy.json").read_text()).items()
        if not k.startswith("_")
    }
    s3 = s3_client()
    writer = S3RawPayloadWriter(s3, BUCKET)
    publisher = S3RawEventPublisher(s3, BUCKET, TENANT, partitions=4)

    async def run() -> int:
        n = 0
        for source, items in data.items():
            for i in items:
                ref = await writer.write(source, i["id"], i["raw"])  # snapshot first ...
                await publisher.publish(
                    RawEvent(  # ... then an event that only references it
                        source=source,
                        source_type="dummy",
                        source_ref=i["id"],
                        source_url=f"https://dummy.invalid/{i['id']}",
                        snapshot_ref=ref,
                        checksum=payload_checksum(i["raw"]),
                        retrieved_at=datetime.now(UTC),
                        scope="demo",
                        source_version="2026-01-01T00:00:00.000Z",
                        acl=i.get("acl", {}),
                    )
                )
                n += 1
        return n

    print(f"landed {asyncio.run(run())} dummy documents in {BUCKET}")  # noqa: T201


def normalize(input_file: str | None = None) -> None:
    """Write the payloads in the connector normalize layout: normalize_id/<tenant>/<normalize_id>/<id>.json.

    Input is the dummy file by default, or a JSON file of {source: [{id, raw}]} given on the command line.
    Each object is {source, object_key, label, masked, payload}; payload is the source document, which the existing
    parser reads. The real normalize step (services/connectors/normalize_job.py) masks it first; the dummy data has no secrets."""
    path = Path(input_file) if input_file else ROOT / "scripts/sample_data/dummy.json"
    data = {k: v for k, v in json.loads(path.read_text()).items() if not k.startswith("_")}
    s3 = s3_client()
    n = 0
    for source, items in data.items():
        for i in items:
            doc = {"source": source, "object_key": f"raw/{source}/{i['id']}.json", "label": {}, "masked": {},
                   "payload": i["raw"]}
            # The file name is unique per source (the same id can come from two sources), as in normalize_job._unique_names.
            name = f"{source}-{i['id'].replace('/', '_')}"       # a file name has no '/' (normalize_job takes the last segment)
            s3.put_object(Bucket=BUCKET, Key=f"normalize_id/{TENANT}/{NORMALIZE_ID}/{name}.json",
                          Body=json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False).encode(),
                          ContentType="application/json")
            n += 1
    print(f"normalized {n} object(s) under normalize_id/{TENANT}/{NORMALIZE_ID}/ in {BUCKET}")  # noqa: T201


def _normalized_keys() -> list[str]:
    s3 = s3_client()
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix="normalize_id/"):
        keys += [o["Key"] for o in page.get("Contents", []) if o["Key"].endswith(".json")]
    return sorted(keys)


def _raw_event_keys() -> list[str]:
    s3 = s3_client()
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix="bus/"):
        for obj in page.get("Contents", []):
            if "/raw." in obj["Key"]:
                keys.append(obj["Key"])
    return sorted(keys)


def announce(include_raw: bool = True) -> None:
    """Announce objects to the queue. The normalized flow is the input (include_raw=False, the command-line default);
    raw.* events are the earlier path, kept for its tests."""
    sqs = sqs_client()
    url = sqs.get_queue_url(QueueName=QUEUE)["QueueUrl"]
    keys = (_raw_event_keys() if include_raw else []) + _normalized_keys()
    for key in keys:
        # The same body S3 sends on an object-created notification; the handler reads it unchanged.
        body = {
            "Records": [
                {
                    "eventSource": "aws:s3",
                    "eventName": "ObjectCreated:Put",
                    "s3": {"bucket": {"name": BUCKET}, "object": {"key": quote_plus(key)}},
                }
            ]
        }
        sqs.send_message(QueueUrl=url, MessageBody=json.dumps(body))
    print(f"announced {len(keys)} object(s) to {QUEUE}")  # noqa: T201


def work(max_rounds: int = 50) -> dict[str, int]:
    _env_for_pipeline()
    from usep.adapters.aws_lambda import pipeline_handler as ph

    sqs = sqs_client()
    url = sqs.get_queue_url(QueueName=QUEUE)["QueueUrl"]
    totals: Counter[str] = Counter()
    for _ in range(max_rounds):
        msgs = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=1).get(
            "Messages", []
        )
        if not msgs:
            break
        records = [{"eventSource": "aws:sqs", "messageId": m["MessageId"], "body": m["Body"]} for m in msgs]
        out = ph.handler({"Records": records}, _s3=None)
        failed = {f["itemIdentifier"] for f in out["batchItemFailures"]}
        for m in msgs:
            if m["MessageId"] not in failed:
                sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
        for k in ("handled", "entities", "edges", "links", "evidence_only", "quarantined", "retracted"):
            totals[k] += out.get(k, 0)
        totals["failed"] += len(failed)
    print("worked:", dict(totals))  # noqa: T201
    return dict(totals)


def graph(out: str | None = None) -> dict[str, int]:
    """Project the entity.* events in the bucket into a knowledge graph and write Graphify's graph.json.

    Uses the existing projection (usep.graph.entity_events.build_graph) and the restricted Graphify export.
    Writes <out>/graphify-out/graph.json; the default is output/ontology under the repo.
    """
    from usep.graph.adapters.graphify import write_graphify
    from usep.graph.entity_events import build_graph
    from usep.graph.export_filter import restrict_for_export
    from usep.ontology.bundle import OntologyBundle
    from usep.ontology.view import OntologyView

    view = OntologyView(
        OntologyBundle.load(ROOT / "ontology", [p.split("@")[0] for p in PINS], allow_reference=True),
        ROOT / "ontology",
    )
    s3 = s3_client()
    events = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix="bus/entity."):
        for obj in page.get("Contents", []):
            events.append(json.loads(s3.get_object(Bucket=BUCKET, Key=obj["Key"])["Body"].read()))
    result = build_graph(view, TENANT, events)
    from usep.adapters.s3.ontology_snapshot import stamp_now, write_tenant_snapshot

    stamp = stamp_now()
    snapshots = write_tenant_snapshot(s3, BUCKET, TENANT, view, events, pins=PINS, stamp=stamp)
    neo4j_result = _neo4j_after_snapshot(s3, stamp)
    out_dir = Path(out) if out else ROOT / "output" / "ontology"
    # Owner view: the full graph. The restricted export keeps only open, low-sensitivity nodes and is for outside consumers.
    path = write_graphify(result.result.graph, out_dir)
    restricted = restrict_for_export(result.result.graph).graph
    counts = {
        "entity_events": len(events),
        "nodes": len(result.result.graph.nodes),
        "edges": len(result.result.graph.edges),
        "unresolved_edges": len(result.unresolved),
        "nodes_in_restricted_export": len(restricted.nodes),
        "snapshots": len(snapshots),
    }
    print(f"graph: {counts} -> {path}")  # noqa: T201
    if neo4j_result is not None:
        print(f"neo4j: {neo4j_result}")  # noqa: T201
    return counts


def _neo4j_after_snapshot(s3: Any, stamp: str) -> dict[str, Any] | None:
    """Send the S3 notification that a deployed bucket would send for this snapshot's manifest, to the Neo4j handler.
    Runs only when NEO4J_PASSWORD is set (in .env). Without it the step is skipped, the snapshot is still written."""
    from usep.adapters.aws_lambda.neo4j_handler import handler
    from usep.graph.adapters.neo4j.loader import read_env_file

    for key, value in read_env_file(ROOT / ".env").items():
        os.environ.setdefault(key, value)
    if not os.environ.get("NEO4J_PASSWORD"):
        return None
    os.environ.setdefault("USEP_BUS_BUCKET", BUCKET)
    os.environ.setdefault("USEP_TENANT_ID", TENANT)
    key = f"ontology/{TENANT}/{stamp}/manifest.json"
    notification = {"Records": [{"s3": {"bucket": {"name": BUCKET}, "object": {"key": key}}}]}
    event = {"Records": [{"messageId": f"local-{stamp}", "body": json.dumps(notification)}]}
    return handler(event, _s3=s3)


def status() -> None:
    sqs = sqs_client()
    url = sqs.get_queue_url(QueueName=QUEUE)["QueueUrl"]
    dlq = sqs.get_queue_url(QueueName=DLQ)["QueueUrl"]
    for name, u in (("queue", url), ("dead-letter", dlq)):
        a = sqs.get_queue_attributes(
            QueueUrl=u,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )["Attributes"]
        print(
            f"{name:<12} visible={a['ApproximateNumberOfMessages']} in-flight={a['ApproximateNumberOfMessagesNotVisible']}"
        )  # noqa: T201
    s3 = s3_client()
    counts: Counter[str] = Counter()
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
        for obj in page.get("Contents", []):
            top = obj["Key"].split("/")[0]
            sub = obj["Key"].split("/")[1] if "/" in obj["Key"] else ""
            counts[
                f"{top}/{sub.split('.')[0] if sub.startswith(('raw.', 'entity', 'evidence', 'quarantine')) else sub}"
            ] += 1
    for k, v in sorted(counts.items()):
        print(f"  {k:<40} {v}")  # noqa: T201


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["reset", "setup", "land", "normalize", "announce", "work", "graph", "status"])
    ap.add_argument("input", nargs="?", help="normalize only: JSON file of {source: [{id, raw}]} (default: dummy data)")
    args = ap.parse_args(argv)
    {
        "reset": reset,
        "setup": setup,
        "land": land,
        "normalize": lambda: normalize(args.input),
        "announce": lambda: announce(include_raw=False),
        "work": work,
        "graph": graph,
        "status": status,
    }[args.command]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
