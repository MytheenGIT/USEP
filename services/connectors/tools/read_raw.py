"""Decrypt one raw or normalized JSON file from the object store and print it.

    python -m tools.read_raw <object_key>      # e.g. raw_data/<connector_id>/<activity_id>/<datetime>/<file>.json

Decrypting needs the encryption key, so it works only where the service itself runs.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys

from config import get_settings
from raw_store import make_object_store
from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.ingestion.raw.envelope import open_envelope, parse


async def _main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    settings = get_settings()
    if not settings.tenant_id:
        print("TENANT_ID is not set", file=sys.stderr)
        return 2
    from container import _kek

    store = make_object_store(settings)
    keys = LocalKeyEncryption(_kek(settings))
    envelope = parse(await store.get(argv[0]))
    data_key = await keys.unwrap(settings.tenant_id, envelope.wrapped_key, envelope.kek_id)
    plaintext = open_envelope(envelope, data_key, aad=argv[0].encode("utf-8"))
    print(json.dumps(json.loads(plaintext), indent=2))
    print(f"sha256: {hashlib.sha256(plaintext).hexdigest()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
