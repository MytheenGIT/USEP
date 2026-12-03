"""List the normalized files in S3, or decrypt one and print it.

    python -m tools.read_normalized                  # list every normalized file
    python -m tools.read_normalized <object_key>     # decrypt and print one

Needs INGESTION_RAW_STORE=s3 and the key-encryption key, so it works only where the service itself runs.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from typing import Any
from uuid import UUID

import boto3

from config import get_settings
from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.ingestion.raw.crypto import decrypt, unpack


async def open_normalized(blob: bytes, object_key: str, tenant_id: UUID, keys: LocalKeyEncryption) -> dict[str, Any]:
    header, body = blob.split(b"\n", 1)
    meta = json.loads(header)
    data_key = await keys.unwrap(tenant_id, base64.b64decode(meta["wrapped_dek"]), meta["kek_id"])
    return json.loads(decrypt(unpack(body), data_key, aad=object_key.encode() + str(tenant_id).encode()))


async def _main(argv: list[str]) -> int:
    settings = get_settings()
    if settings.raw_store != "s3":
        print("INGESTION_RAW_STORE must be s3: the normalized files are in the bucket", file=sys.stderr)
        return 2
    s3 = boto3.client("s3", region_name=settings.s3_region)
    if argv:
        blob = s3.get_object(Bucket=settings.s3_bucket, Key=argv[0])["Body"].read()
        keys = LocalKeyEncryption(base64.b64decode(settings.dev_kek_b64))
        print(json.dumps(await open_normalized(blob, argv[0], settings.tenant_id, keys), indent=2, ensure_ascii=False))
        return 0
    objects = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.s3_bucket, Prefix="normalized/")
               for o in page.get("Contents", [])]
    for obj in sorted(objects, key=lambda o: o["LastModified"]):
        print(f"{obj['LastModified']:%Y-%m-%d %H:%M:%S}  {obj['Size']:>8}  {obj['Key']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
