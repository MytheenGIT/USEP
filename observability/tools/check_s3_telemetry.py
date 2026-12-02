"""List and decode the telemetry in the bucket: objects per signal, span and log counts, metric names.

Local (the bucket is inside the container; run it there):
    docker exec -e AWS_ACCESS_KEY_ID=test -e AWS_SECRET_ACCESS_KEY=test usep-local-s3 \
      python /app/observability/tools/check_s3_telemetry.py --endpoint http://127.0.0.1:4566

AWS (after the real bucket exists, with AWS credentials in the environment):
    .venv/bin/python observability/tools/check_s3_telemetry.py --region ap-south-1
"""

from __future__ import annotations

import argparse
import gzip
import json

import boto3

PREFIXES = ("observability/otel/traces/", "observability/otel/logs/", "observability/otel/metrics/")


def _records(body: bytes) -> list[dict]:
    return [json.loads(line) for line in gzip.decompress(body).decode().splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bucket", default="usep-observability-telemetry")
    parser.add_argument("--region", default="ap-south-1")
    parser.add_argument("--endpoint", default=None, help="S3 endpoint; omit for AWS")
    args = parser.parse_args()
    s3 = boto3.client("s3", region_name=args.region, endpoint_url=args.endpoint)
    failed = False
    for prefix in PREFIXES:
        objects = s3.list_objects_v2(Bucket=args.bucket, Prefix=prefix).get("Contents", [])
        print(f"{prefix}: {len(objects)} object(s)")  # noqa: T201
        if not objects:
            failed = True
            continue
        latest = max(objects, key=lambda o: o["LastModified"])
        print(f"  latest: {latest['Key']} ({latest['Size']} bytes, gzip)")  # noqa: T201
        body = s3.get_object(Bucket=args.bucket, Key=latest["Key"])["Body"].read()
        docs = _records(body)
        if "traces" in prefix:
            spans = [s for d in docs for rs in d["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]
            print(f"  spans: {len(spans)}  names: {sorted({s['name'] for s in spans})}")  # noqa: T201
        elif "logs" in prefix:
            logs = [r for d in docs for rl in d["resourceLogs"] for sl in rl["scopeLogs"] for r in sl["logRecords"]]
            bodies = [r.get("body", {}).get("stringValue", "<non-string body>") for r in logs]
            print(f"  log records: {len(logs)}  bodies: {bodies}")  # noqa: T201
        else:
            names = sorted({m["name"] for d in docs for rm in d["resourceMetrics"] for sm in rm["scopeMetrics"] for m in sm["metrics"]})
            print(f"  metrics: {names}")  # noqa: T201
    print("OK: all three signals present" if not failed else "MISSING: a signal has no objects yet")  # noqa: T201
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
