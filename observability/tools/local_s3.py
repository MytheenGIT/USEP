"""Local S3 for development: an in-memory S3 endpoint with the telemetry bucket already created.

Setup once (keeps the project venv free of server-only packages):
    python3 -m venv ~/.usep-local-s3
    ~/.usep-local-s3/bin/pip install "moto[server]" boto3

Run (leave it open; Ctrl+C stops it):
    ~/.usep-local-s3/bin/python observability/tools/local_s3.py

Endpoint: http://127.0.0.1:4566, region ap-south-1, credentials test/test (moto accepts any values).
Data is in memory only and disappears when the script stops. This is not AWS: check the real exporter against a dev bucket.
"""

from __future__ import annotations

import argparse
import time

import boto3
from moto.server import ThreadedMotoServer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bucket", default="usep-observability-telemetry")
    parser.add_argument("--port", type=int, default=4566)
    # Default is this machine only. Inside a container on a private network, pass 0.0.0.0 so other containers can reach it.
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--region", default="ap-south-1")
    args = parser.parse_args(argv)

    server = ThreadedMotoServer(ip_address=args.host, port=args.port, verbose=False)
    server.start()
    endpoint = f"http://127.0.0.1:{args.port}"
    s3 = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=args.region,
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    s3.create_bucket(Bucket=args.bucket, CreateBucketConfiguration={"LocationConstraint": args.region})
    print(f"S3 at {endpoint}; bucket {args.bucket} ready in {args.region}. Ctrl+C to stop.")  # noqa: T201
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
