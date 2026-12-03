from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes.sync import router
from common.connector_base import ScopeFetch
from common.source_document import SourceType
from tests.conftest import FakeConnector, make_source_document
from sync_service import SyncService


class _FakeCursorManager:
    async def start_batch(self, source, scope):
        class Batch:
            cursor = None
            fetch_from = None

        return Batch()

    async def advance(self, batch, new_cursor, outcomes):
        pass


class _FakeWriter:
    digests: list = []
    landed: list = []
    bytes_written = 0

    async def write(self, *args, **kwargs):
        from usep.ingestion.raw.writer import Outcome

        class Result:
            outcome = Outcome.WRITTEN
            reason = None

        return Result()


class _FakeAudit:
    async def record(self, event):
        pass


def _client(connectors) -> TestClient:
    service = SyncService(
        connectors=connectors,
        cursor_manager_factory=lambda _store: _FakeCursorManager(),
        writer_factory=lambda *_args, **_kw: _FakeWriter(),
        audit_writer_factory=lambda _trace_id: _FakeAudit(),
    )
    app = FastAPI()
    app.state.sync_service = service
    app.include_router(router)
    client = TestClient(app)
    client.service = service  # type: ignore[attr-defined]
    return client


def test_sync_one_succeeds_and_omits_documents_by_default() -> None:
    client = _client({"jira": FakeConnector(SourceType.JIRA, [make_source_document()], scopes=["only"])})

    r = client.post("/sync/jira")

    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "success"
    assert body["documents"] == []  # include_documents now defaults to False


def test_unknown_source_is_404() -> None:
    client = _client({"jira": FakeConnector(SourceType.JIRA, [], scopes=["only"])})
    assert client.post("/sync/nope").status_code == 404


def test_unknown_scope_is_400() -> None:
    client = _client({"jira": FakeConnector(SourceType.JIRA, [], scopes=["only"])})
    assert client.post("/sync/jira", params={"scope": "missing"}).status_code == 400


def test_failed_run_maps_to_502() -> None:
    class BoomConnector(FakeConnector):
        async def fetch_scope(self, scope, cursor):
            raise ConnectionError("upstream down")

    client = _client({"jira": BoomConnector(SourceType.JIRA, [], scopes=["only"])})

    r = client.post("/sync/jira")

    assert r.status_code == 502
    assert r.json()["status"] == "failed"


def test_a_run_already_in_flight_answers_409_instead_of_starting_a_second_one() -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class SlowConnector(FakeConnector):
        async def fetch_scope(self, scope, cursor):
            started.set()
            await release.wait()
            return ScopeFetch()

    client = _client({"jira": SlowConnector(SourceType.JIRA, [], scopes=["only"])})

    async def run() -> None:
        task = asyncio.create_task(client.service.sync_source("jira"))  # type: ignore[attr-defined]
        await started.wait()
        response = client.post("/sync/jira")
        assert response.status_code == 409
        release.set()
        await task

    asyncio.run(run())


def test_sync_all_reports_every_source_even_when_one_fails() -> None:
    class BoomConnector(FakeConnector):
        async def fetch_scope(self, scope, cursor):
            raise ConnectionError("upstream down")

    client = _client({
        "jira": FakeConnector(SourceType.JIRA, [make_source_document()], scopes=["only"]),
        "gitlab": BoomConnector(SourceType.GITLAB, [], scopes=["only"]),
    })

    r = client.post("/sync/all")

    assert r.status_code == 200
    statuses = {row["source"]: row["status"] for row in r.json()}
    assert statuses == {"jira": "success", "gitlab": "failed"}
