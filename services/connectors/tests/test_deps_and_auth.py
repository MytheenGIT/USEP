from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import api_router


class _FakeSyncService:
    """Just enough of SyncService for the /results and /sync dependencies to resolve."""

    available_sources = ["jira", "gitlab", "confluence", "figma", "github", "servicenow", "ado"]

    def active_run(self, source: str) -> str | None:
        return None


def _app(tmp_path, **state) -> TestClient:
    app = FastAPI()
    app.state.output_dir = str(tmp_path)
    for name, value in state.items():
        setattr(app.state, name, value)
    app.include_router(api_router)
    return TestClient(app)


def test_health_is_open_without_a_token(tmp_path) -> None:
    assert _app(tmp_path, api_token="s3cret").get("/health").status_code == 200


def test_protected_routes_need_the_bearer_token(tmp_path) -> None:
    client = _app(tmp_path, api_token="s3cret", sync_service=_FakeSyncService())

    assert client.get("/results/jira").status_code == 401
    assert client.get("/results/jira", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/results/jira", headers={"Authorization": "Basic s3cret"}).status_code == 401
    assert client.get("/results/jira", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_no_token_configured_fails_closed(tmp_path) -> None:
    assert _app(tmp_path).get("/results/jira").status_code == 503
    assert _app(tmp_path, api_token="").post("/sync/jira").status_code == 503


def test_auth_can_be_disabled_explicitly(tmp_path) -> None:
    assert _app(tmp_path, auth_disabled=True, sync_service=_FakeSyncService()).get("/results/jira").status_code == 200


def test_missing_app_state_is_a_clear_503(tmp_path) -> None:
    client = _app(tmp_path, auth_disabled=True)  # sync_service was never set on app.state

    response = client.post("/sync/jira")

    assert response.status_code == 503
    assert "sync_service" in response.json()["detail"]

    client.app.state.sync_service = None
    assert client.post("/sync/jira").status_code == 503
