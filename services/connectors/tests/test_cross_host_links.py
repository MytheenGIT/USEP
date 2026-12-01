import httpx
import pytest

from common.client_base import BaseAPIClient, CrossHostLinkError


def _client(handler) -> BaseAPIClient:
    return BaseAPIClient(base_url="https://api.example.com", headers={"Authorization": "Bearer SECRET"}, transport=httpx.MockTransport(handler))


async def test_a_next_link_on_another_host_is_refused_before_any_request_is_sent() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={})

    client = _client(handler)
    with pytest.raises(CrossHostLinkError):
        await client.get_json("https://attacker.example.net/collect?page=2")
    assert seen == []  # the bearer token never left


async def test_a_link_on_the_same_host_is_followed() -> None:
    client = _client(lambda request: httpx.Response(200, json={"ok": True}))
    assert await client.get_json("https://api.example.com/items?page=2") == {"ok": True}


async def test_an_attachment_on_another_host_is_refused() -> None:
    client = _client(lambda request: httpx.Response(200, content=b"x"))
    with pytest.raises(CrossHostLinkError):
        await client.get_bytes("https://media.example.net/file.bin", 100)
