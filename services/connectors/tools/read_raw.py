"""Look at what has landed: list the raw objects of one source scope, or decrypt one and print it.

    python -m tools.read_raw <source> <scope_id>        # list object keys in that scope
    python -m tools.read_raw <object_key>               # decrypt and print one

Decrypting needs the key-encryption key, so it works only where the service itself runs.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys

from config import get_settings
from normalize_job import read_raw_object
from raw_store import make_object_store

from usep.adapters.local_kek.key_store import LocalKeyEncryption


async def _main(argv: list[str]) -> int:
    settings = get_settings()
    if not settings.tenant_id:
        print("USEP_INGESTION_TENANT_ID is not set", file=sys.stderr)
        return 2
    store = make_object_store(settings)
    if len(argv) == 2:
        for key in await store.list_keys(f"raw/{settings.tenant_id}/{argv[0]}/{argv[1]}/"):
            print(key)
        return 0
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    keys = LocalKeyEncryption(base64.b64decode(settings.dev_kek_b64))
    print(json.dumps(await read_raw_object(store, keys, settings.tenant_id, argv[0]), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
