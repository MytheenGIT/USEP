"""Apply the telemetry retention in observability/config/telemetry-storage.yaml as an S3 lifecycle rule.

    python observability/tools/apply_s3_lifecycle.py            # apply
    python observability/tools/apply_s3_lifecycle.py --dry-run  # print the rules only

Credentials come from the standard AWS environment variables. Nothing secret is printed.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

CONFIG = Path(__file__).resolve().parents[1] / "config" / "telemetry-storage.yaml"


def lifecycle_rules(config: dict[str, Any]) -> dict[str, Any]:
    """One expiration rule per signal prefix, all at the same retention."""
    days = int(config["retention_days"])
    rules = [
        {
            "ID": f"expire-{signal}",
            "Filter": {"Prefix": f"{prefix}/"},
            "Status": "Enabled",
            "Expiration": {"Days": days},
        }
        for signal, prefix in config["prefixes"].items()
    ]
    return {"Rules": rules}


def merged_rules(existing: dict | None, new: dict) -> dict:
    """The bucket's other lifecycle rules, kept, plus the telemetry rules. Only rules named expire-* are replaced."""
    kept = [r for r in (existing or {}).get("Rules", []) if not str(r.get("ID", "")).startswith("expire-")]
    return {"Rules": kept + new["Rules"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the lifecycle rules and exit")
    args = parser.parse_args(argv)
    config = yaml.safe_load(CONFIG.read_text())
    lifecycle = lifecycle_rules(config)
    if args.dry_run:
        print(json.dumps(lifecycle, indent=2))  # noqa: T201
        return 0
    import boto3
    from botocore.exceptions import ClientError

    s3 = boto3.client("s3", region_name=config["region"])
    try:
        existing = s3.get_bucket_lifecycle_configuration(Bucket=config["bucket"])
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchLifecycleConfiguration":
            raise
        existing = None
    s3.put_bucket_lifecycle_configuration(
        Bucket=config["bucket"], LifecycleConfiguration=merged_rules(existing, lifecycle)
    )
    print(f"lifecycle applied to {config['bucket']}: {config['retention_days']} days")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
