"""Copy every object in the telemetry bucket to a folder, keeping the key paths, so DBeaver (DuckDB) can read them.

Run inside the local S3 container, then copy the folder out:
    docker exec -e AWS_ACCESS_KEY_ID=test -e AWS_SECRET_ACCESS_KEY=test usep-local-s3 \
      python /app/observability/tools/export_s3_local.py --endpoint http://127.0.0.1:4566 --out /tmp/s3-export
    docker cp usep-local-s3:/tmp/s3-export ~/usep-s3-export
"""

from __future__ import annotations

import argparse
import pathlib

import boto3


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bucket", default="usep-observability-telemetry")
    parser.add_argument("--region", default="ap-south-1")
    parser.add_argument("--endpoint", default=None)
    parser.add_argument("--out", required=True, type=pathlib.Path)
    args = parser.parse_args()
    s3 = boto3.client("s3", region_name=args.region, endpoint_url=args.endpoint)
    count = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=args.bucket):
        for obj in page.get("Contents", []):
            target = (args.out / obj["Key"]).resolve()
            if not target.is_relative_to(args.out.resolve()):
                raise SystemExit(f"refusing key outside the export folder: {obj['Key']!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(s3.get_object(Bucket=args.bucket, Key=obj["Key"])["Body"].read())
            count += 1
    print(f"exported {count} object(s) to {args.out}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
