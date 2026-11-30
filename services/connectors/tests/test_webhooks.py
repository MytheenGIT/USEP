from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes.webhooks import router

SECRET = "hook-secret"
PUSH = {"object_kind": "push", "project": {"id": 42, "path_with_namespace": "Payments/Checkout"}}


class _Service:
    available_sources = ["gitlab"]

    def scopes(self, source):
        return ["https://gitlab.com/payments/checkout.git", "77"]


class _Scheduler:
    def __init__(self) -> None:
        self.changed: list[tuple[str, str]] = []

    def scope_changed(self, source, scope) -> None:
        self.changed.append((source, scope))


def _client(secret: str = SECRET) -> tuple[TestClient, _Scheduler]:
    app = FastAPI()
    app.state.sync_service = _Service()
    app.state.scheduler = scheduler = _Scheduler()
    app.state.settings = SimpleNamespace(gitlab=SimpleNamespace(webhook_secret=secret))
    app.include_router(router)
    return TestClient(app), scheduler


def _post(client, body, token=SECRET):
    return client.post("/webhooks/gitlab", json=body, headers={"X-Gitlab-Token": token} if token is not None else {})


def test_a_push_to_a_read_repository_syncs_that_scope() -> None:
    client, scheduler = _client()
    r = _post(client, PUSH)
    assert r.status_code == 202 and r.json() == {"status": "accepted"}
    assert scheduler.changed == [("gitlab", "https://gitlab.com/payments/checkout.git")]  # matched by path, case ignored


def test_a_project_can_be_matched_by_its_numeric_id() -> None:
    client, scheduler = _client()
    _post(client, {"object_kind": "merge_request", "project": {"id": 77, "path_with_namespace": "other/thing"}})
    assert scheduler.changed == [("gitlab", "77")]


def test_a_wrong_or_missing_token_is_refused_and_nothing_syncs() -> None:
    client, scheduler = _client()
    assert _post(client, PUSH, token="nope").status_code == 401
    assert _post(client, PUSH, token=None).status_code == 401
    assert scheduler.changed == []


def test_without_a_configured_secret_the_webhook_is_closed() -> None:
    client, scheduler = _client(secret="")
    assert _post(client, PUSH, token="").status_code == 503
    assert scheduler.changed == []


def test_other_events_and_other_projects_are_ignored() -> None:
    client, scheduler = _client()
    assert _post(client, {"object_kind": "pipeline", "project": PUSH["project"]}).json() == {"status": "ignored"}
    assert _post(client, {"object_kind": "push", "project": {"id": 5, "path_with_namespace": "not/read"}}).json() == {"status": "ignored"}
    assert scheduler.changed == []
