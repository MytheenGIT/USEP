"""The documents a configuration's graph is built from: the normalized files in S3, read back into their typed models.

A connector's normalize runs are read oldest first, and the newest copy of each object wins: a delta run's files hold
only what changed, so the earlier files are needed to see the whole of what the connector holds.
"""

from __future__ import annotations

import json

from common.source_document import SourceDocument
from console_api.documents import model_for
from usep.ingestion.raw.envelope import open_envelope, parse


def normalized_prefix(normalization_id) -> str:
    return f"normalized_data/{normalization_id}/"


async def load_connector_documents(registry, object_store, key_store, tenant_id, connector_row_id, source: str) -> list[SourceDocument]:
    documents: dict[tuple[str, str], SourceDocument] = {}
    for normalization_id, read_at in await registry.passed_normalizations(connector_row_id):
        for key in await object_store.list_keys(normalized_prefix(normalization_id)):
            envelope = parse(await object_store.get(key))
            data_key = await key_store.unwrap(tenant_id, envelope.wrapped_key, envelope.kek_id)
            payload = json.loads(open_envelope(envelope, data_key, aad=key.encode("utf-8")))["payload"]
            payload.setdefault("retrieved_at", read_at.isoformat() if read_at else "1970-01-01T00:00:00+00:00")
            document = model_for(source, str(payload.get("source_type", ""))).model_validate(payload)
            documents[(document.source_type, document.source_object_id)] = document
    return list(documents.values())
