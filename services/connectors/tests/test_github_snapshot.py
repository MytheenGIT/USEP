from __future__ import annotations

import base64

import httpx

from github.client import GitHubClient
from github.connector import GitHubConnector
from github.models import GitHubFileDocument

BASE = "https://api.github.com"
REPO = {"full_name": "acme/checkout", "default_branch": "main", "private": True, "visibility": "private",
        "html_url": "https://github.com/acme/checkout"}


def _handler(tree: list[dict], blobs: dict[str, bytes]):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/checkout":
            return httpx.Response(200, json=REPO)
        if path == "/repos/acme/checkout/pulls":
            return httpx.Response(200, json=[])
        if path == "/repos/acme/checkout/git/trees/main":
            return httpx.Response(200, json={"tree": tree, "truncated": False})
        sha = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"content": base64.b64encode(blobs[sha]).decode(), "encoding": "base64"})
    return handler


async def test_snapshot_keeps_text_files_and_skips_binary_and_over_limit() -> None:
    tree = [
        {"type": "blob", "path": "app/main.py", "sha": "a1", "size": 12},
        {"type": "blob", "path": "logo.png", "sha": "b1", "size": 8},
        {"type": "blob", "path": "big.txt", "sha": "c1", "size": 5000},
        {"type": "tree", "path": "app", "sha": "t1", "size": 0},
    ]
    blobs = {"a1": b"print('hi')\n", "b1": b"\x89PNG\r\n\x1a\n\x00", "c1": b"x" * 5000}
    client = GitHubClient(BASE, "tok", transport=httpx.MockTransport(_handler(tree, blobs)))
    connector = GitHubConnector(client, ["acme/checkout"], snapshot_enabled=True, snapshot_max_file_bytes=100)

    fetch = await connector.fetch_scope("acme/checkout", None)

    assert [d.path for d in fetch.documents] == ["app/main.py"]
    (doc,) = fetch.documents
    assert isinstance(doc, GitHubFileDocument)
    assert doc.text == "print('hi')\n" and doc.source_version is None and doc.source_object_id == "acme/checkout:app/main.py"
    assert fetch.errors == []
