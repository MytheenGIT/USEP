from __future__ import annotations

import base64

import httpx

from gitlab.client import GitLabClient
from gitlab.connector import GitLabConnector
from gitlab.models import GitLabFileDocument

BASE = "https://gitlab.example"
PROJECT = {"id": 7, "path_with_namespace": "acme/checkout", "default_branch": "main", "web_url": "https://gitlab.example/acme/checkout", "visibility": "private"}


def _handler(tree: list[dict], blobs: dict[str, bytes]):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v4/projects/7":
            return httpx.Response(200, json=PROJECT)
        if path == "/api/v4/projects/7/merge_requests":
            return httpx.Response(200, json=[])
        if path == "/api/v4/projects/7/repository/tree":
            return httpx.Response(200, json=tree)
        sha = path.rsplit("/", 1)[-1]
        data = blobs[sha]
        return httpx.Response(200, json={"size": len(data), "content": base64.b64encode(data).decode(), "encoding": "base64"})
    return handler


async def test_snapshot_keeps_text_files_and_skips_binary_and_over_limit() -> None:
    tree = [
        {"type": "blob", "id": "a1", "path": "app/main.py"},
        {"type": "blob", "id": "b1", "path": "logo.png"},
        {"type": "blob", "id": "c1", "path": "big.txt"},
        {"type": "tree", "id": "t1", "path": "app"},
    ]
    blobs = {"a1": b"print('hi')\n", "b1": b"\x89PNG\r\n\x1a\n\x00", "c1": b"x" * 5000}
    client = GitLabClient(BASE, "tok", transport=httpx.MockTransport(_handler(tree, blobs)))
    connector = GitLabConnector(client, ["7"], snapshot_enabled=True, snapshot_max_file_bytes=100)

    fetch = await connector.fetch_scope("7", None)

    assert [d.path for d in fetch.documents] == ["app/main.py"]
    (doc,) = fetch.documents
    assert isinstance(doc, GitLabFileDocument)
    assert doc.text == "print('hi')\n" and doc.source_version is None
    assert doc.source_object_id == "acme/checkout:app/main.py"
    assert fetch.errors == []
