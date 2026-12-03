from __future__ import annotations

import httpx

from ado.client import AdoClient
from ado.connector import AdoConnector
from common.binary_store import LocalBinaryStore

BASE = "https://dev.azure.com/acme"
REPO_ITEMS = "/acme/checkout/_apis/git/repositories/r1/items"


def _handler(request: httpx.Request) -> httpx.Response:
    path, params = request.url.path, request.url.params
    if path == REPO_ITEMS and params.get("path") == "app/main.py":
        return httpx.Response(200, content=b"print('hi')\n")
    if path == REPO_ITEMS and params.get("path") == "logo.png":
        return httpx.Response(200, content=b"\x89PNG\x00\x01")
    if path.endswith("/checkout/_apis/wit/wiql"):
        return httpx.Response(200, json={"workItems": [{"id": 101}]})
    if path.endswith("/checkout/_apis/wit/workitems"):
        return httpx.Response(200, json={"value": [{
            "id": 101, "fields": {"System.Title": "Retry", "System.ChangedDate": "2026-11-01T00:00:00Z"},
            "relations": [{"rel": "AttachedFile", "url": f"{BASE}/_apis/wit/attachments/g1?fileName=log.txt",
                           "attributes": {"name": "log.txt", "resourceSize": 5}}],
        }]})
    if path.endswith("/_apis/wit/workItems/101/comments"):
        return httpx.Response(200, json={"comments": [{"id": 1, "text": "Looks good"}]})
    if path == "/acme/_apis/wit/attachments/g1":
        return httpx.Response(200, content=b"oops!")
    if path.endswith("/checkout/_apis/git/repositories"):
        return httpx.Response(200, json={"value": [{"id": "r1", "name": "checkout", "defaultBranch": "refs/heads/main"}]})
    if path == REPO_ITEMS:
        return httpx.Response(200, json={"value": [
            {"path": "/", "isFolder": True},
            {"path": "/app/main.py", "isFolder": False, "size": 12, "objectId": "o1"},
            {"path": "/logo.png", "isFolder": False, "size": 8, "objectId": "o2"},
        ]})
    if path.endswith("/_apis/git/repositories/r1/pullrequests"):
        return httpx.Response(200, json={"value": [{"pullRequestId": 5, "title": "Fix", "description": "d"}]})
    if path.endswith("/_apis/git/repositories/r1/pullrequests/5/threads"):
        return httpx.Response(200, json={"value": [{"id": 9, "comments": [{"content": "nit"}]}]})
    return httpx.Response(404)


async def test_ado_keeps_comments_threads_attachments_and_text_files(tmp_path) -> None:
    client = AdoClient(BASE, "pat", transport=httpx.MockTransport(_handler))
    store = LocalBinaryStore(str(tmp_path))
    connector = AdoConnector(client, base_url=BASE, project_names=["checkout"], binary_store=store, snapshot_enabled=True)

    result = await connector.fetch_scope("checkout", None)

    by = {(d.source_type, d.source_object_id): d for d in result.documents}
    item = by[("work_item", "101")]
    assert item.raw_payload["comments_all"][0]["text"] == "Looks good"
    (att,) = item.raw_payload["attachments"]
    assert att["stored_ref"] and att.get("skipped_reason") is None
    assert by[("pull_request", "5")].raw_payload["threads_all"][0]["id"] == 9
    assert by[("repository_file", "checkout:app/main.py")].content == "print('hi')\n"
    assert ("repository_file", "checkout:logo.png") not in by
    assert result.errors == []
