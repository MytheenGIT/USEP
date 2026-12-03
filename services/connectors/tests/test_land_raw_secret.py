from __future__ import annotations

from datetime import UTC, datetime

import pytest

from common.connector_base import ScopeFetch
from common.source_document import SourceDocument, SourceType
from sync_service import SyncService
from usep.ingestion.raw.writer import STORED_SECRET, Outcome, WriteResult

TOKEN = "glpat-" + "t" * 20


class _Writer:
    def __init__(self, result: WriteResult) -> None:
        self._result = result

    async def write(self, source, object_id, payload):
        return self._result


def _doc(object_id: str, text: str = "plain") -> SourceDocument:
    return SourceDocument(
        source=SourceType.JIRA, source_type="issue", source_object_id=object_id,
        source_url="https://example.test", retrieved_at=datetime.now(UTC), title=text,
        raw_payload={"key": object_id, "summary": text}, scope="PROJ",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "reported"),
    [
        (WriteResult(Outcome.WRITTEN, object_key="k"), True),
        (WriteResult(Outcome.WRITTEN, object_key="k", reason=STORED_SECRET), True),
        (WriteResult(Outcome.QUARANTINED, reason="Q-PII"), False),
    ],
)
async def test_quarantined_documents_are_resolved_but_not_reported(result, reported) -> None:
    service = SyncService.__new__(SyncService)
    service._tenant_id, service._metrics = None, None
    out, resolved, _ = await service._land_raw(_Writer(result), ScopeFetch(documents=[_doc("PROJ-1")]), "PROJ")
    assert [d.source_object_id for d in resolved] == ["PROJ-1"]
    assert bool(out.documents) is reported


@pytest.mark.asyncio
async def test_a_secret_document_is_reported_with_the_secret_masked() -> None:
    service = SyncService.__new__(SyncService)
    service._tenant_id, service._metrics = None, None
    result = WriteResult(Outcome.WRITTEN, object_key="k", reason=STORED_SECRET)
    out, _, _ = await service._land_raw(_Writer(result), ScopeFetch(documents=[_doc("PROJ-2", f"deploy {TOKEN}")]), "PROJ")
    (shown,) = out.documents
    assert shown.title == "deploy [REDACTED:GITLAB_PAT]"
    assert shown.raw_payload["summary"] == "deploy [REDACTED:GITLAB_PAT]"
    assert TOKEN not in repr(shown.model_dump())
