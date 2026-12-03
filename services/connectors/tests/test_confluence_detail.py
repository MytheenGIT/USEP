from __future__ import annotations

import httpx

from common.binary_store import LocalBinaryStore
from confluence.client import ConfluenceClient
from confluence.connector import ConfluenceConnector

BASE = "https://acme.atlassian.net"
PAGE = {
    "id": "101", "title": "Runbook", "type": "page", "space": {"key": "OPS"},
    "version": {"number": 3, "when": "2026-11-26T10:30:00.000Z", "by": {"displayName": "Ana"}},
    "body": {"storage": {"value": "<p>Restart the worker</p>"}},
    "_links": {"webui": "/spaces/OPS/pages/101/Runbook"},
}


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/wiki/rest/api/content/search":
        return httpx.Response(200, json={"results": [PAGE]})
    if path.endswith("/child/page"):
        return httpx.Response(200, json={"results": []})
    if path.endswith("/version"):
        return httpx.Response(200, json={"results": []})
    if path.endswith("/child/comment"):
        return httpx.Response(200, json={"results": [
            {"id": "c1", "body": {"storage": {"value": "<p>Done</p>"}}, "version": {"by": {"displayName": "Ben"}, "when": "2026-11-27T08:00:00.000Z"}},
            {"id": "c2", "body": {"storage": {"value": "<p>Anon</p>"}}, "version": {}},
        ]})
    if path.endswith("/child/attachment"):
        return httpx.Response(200, json={"results": [
            {"id": "att1", "title": "diagram.png", "metadata": {"mediaType": "image/png"}, "extensions": {"fileSize": 4},
             "_links": {"download": "/download/attachments/101/diagram.png"}},
            {"id": "att2", "title": "huge.bin", "extensions": {"fileSize": 10_000}, "_links": {"download": "/download/attachments/101/huge.bin"}},
        ]})
    if path == "/wiki/download/attachments/101/diagram.png":
        return httpx.Response(200, content=b"PNG!")
    raise AssertionError(path)


async def test_page_keeps_comments_and_stores_attachment_files(tmp_path) -> None:
    client = ConfluenceClient(BASE, "bot@example.com", "token", transport=httpx.MockTransport(_handler))
    store = LocalBinaryStore(str(tmp_path))
    connector = ConfluenceConnector(client, base_url=BASE, space_keys=["OPS"], binary_store=store, attachment_max_bytes=100)

    fetch = await connector.fetch_scope("OPS", None)

    (doc,) = fetch.documents
    assert [(c.comment_id, c.author) for c in doc.comments] == [("c1", "Ben"), ("c2", None)]
    by_name = {a.filename: a for a in doc.attachments}
    assert by_name["diagram.png"].stored_ref and by_name["diagram.png"].skipped_reason is None
    assert by_name["huge.bin"].skipped_reason == "Q-SIZE"
    assert fetch.errors == []
